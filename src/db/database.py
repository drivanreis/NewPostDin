"""Persistência SQLite para deduplicação de artigos RSS e registro de posts."""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.ingest.rss_fetcher import (
    hash_normalized_title,
    normalize_article_url,
    normalize_feed_category,
    normalize_feed_url,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STATE_ROOT = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or _PROJECT_ROOT)
DEFAULT_DB_PATH = _STATE_ROOT / "data" / "newpostdin.db"


class DuplicateFeedError(ValueError):
    """Erro disparado ao tentar cadastrar feed com URL normalizada duplicada."""


class Database:
    """Gerencia tabelas `articles` e `posts` em SQLite local."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            journal_mode = "DELETE" if os.getenv("AWS_LAMBDA_FUNCTION_NAME") else "WAL"
            conn.execute(f"PRAGMA journal_mode={journal_mode};")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    url_hash TEXT NOT NULL UNIQUE,
                    canonical_url_hash TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    title_hash TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    viral_score REAL NOT NULL DEFAULT 0,
                    viral_signals_json TEXT NOT NULL DEFAULT '{}',
                    viral_score_updated_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS feeds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    normalized_url TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL DEFAULT 'geral',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    article_id INTEGER NOT NULL,
                    titulo TEXT NOT NULL,
                    gancho TEXT NOT NULL,
                    corpo TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    preflight_ok INTEGER NOT NULL DEFAULT 0,
                    output_path TEXT NOT NULL DEFAULT '',
                    telegram_message_id INTEGER,
                    telegram_chat_id TEXT NOT NULL DEFAULT '',
                    short_social TEXT NOT NULL DEFAULT '',
                    publication_status_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (article_id) REFERENCES articles(id)
                );

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(posts)").fetchall()
            }
            if "telegram_message_id" not in cols:
                conn.execute("ALTER TABLE posts ADD COLUMN telegram_message_id INTEGER")
            if "telegram_chat_id" not in cols:
                conn.execute(
                    "ALTER TABLE posts ADD COLUMN telegram_chat_id TEXT NOT NULL DEFAULT ''"
                )
            if "short_social" not in cols:
                conn.execute("ALTER TABLE posts ADD COLUMN short_social TEXT NOT NULL DEFAULT ''")
            if "publication_status_json" not in cols:
                conn.execute(
                    "ALTER TABLE posts ADD COLUMN publication_status_json TEXT NOT NULL DEFAULT '{}'"
                )
            article_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(articles)").fetchall()
            }
            if "canonical_url_hash" not in article_cols:
                conn.execute(
                    "ALTER TABLE articles ADD COLUMN canonical_url_hash TEXT NOT NULL DEFAULT ''"
                )
            if "title_hash" not in article_cols:
                conn.execute(
                    "ALTER TABLE articles ADD COLUMN title_hash TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_articles_canonical_url_hash ON articles(canonical_url_hash)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_articles_title_hash ON articles(title_hash)"
            )
            if "viral_score" not in article_cols:
                conn.execute("ALTER TABLE articles ADD COLUMN viral_score REAL NOT NULL DEFAULT 0")
            if "viral_signals_json" not in article_cols:
                conn.execute(
                    "ALTER TABLE articles ADD COLUMN viral_signals_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "viral_score_updated_at" not in article_cols:
                conn.execute(
                    "ALTER TABLE articles ADD COLUMN viral_score_updated_at TEXT NOT NULL DEFAULT ''"
                )

    @staticmethod
    def _hash_url(url: str) -> str:
        return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()

    def upsert_feed(
        self,
        name: str,
        url: str,
        category: str = "geral",
        enabled: bool = True,
    ) -> int:
        """Insere um feed no SQLite garantindo unicidade pela URL normalizada."""
        normalized = normalize_feed_url(url)
        clean_cat = normalize_feed_category(category)
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO feeds (name, url, normalized_url, category, enabled)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (name.strip(), url.strip(), normalized, clean_cat, 1 if enabled else 0),
                )
                return int(cur.lastrowid)
            except sqlite3.IntegrityError as exc:
                raise DuplicateFeedError(f"Feed duplicado para URL: {url}") from exc

    def sync_feeds(self, feeds: list[dict[str, Any]]) -> None:
        """Substitui os feeds persistidos validando unicidade via constraint `UNIQUE`."""
        with self._connect() as conn:
            conn.execute("DELETE FROM feeds")
            for feed in feeds:
                raw_url = str(feed.get("url") or "").strip()
                normalized = normalize_feed_url(raw_url)
                clean_cat = normalize_feed_category(str(feed.get("category") or "geral"))
                try:
                    conn.execute(
                        """
                        INSERT INTO feeds (name, url, normalized_url, category, enabled)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            str(feed.get("name") or "").strip(),
                            raw_url,
                            normalized,
                            clean_cat,
                            1 if feed.get("enabled", True) else 0,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise DuplicateFeedError(f"Feed duplicado para URL: {raw_url}") from exc

    def upsert_article(
        self,
        url: str,
        title: str,
        source: str = "",
        summary: str = "",
        published_at: str = "",
    ) -> bool:
        """Insere artigo se inédito (URL canônica ou hash de título normalizado); retorna True se novo."""
        url_clean = url.strip()
        canonical_url = normalize_article_url(url_clean) or url_clean
        url_hash = self._hash_url(canonical_url)
        title_hash = hash_normalized_title(title)
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT 1 FROM articles
                WHERE url_hash = ?
                   OR (canonical_url_hash != '' AND canonical_url_hash = ?)
                   OR (? != '' AND title_hash != '' AND title_hash = ?)
                LIMIT 1
                """,
                (url_hash, url_hash, title_hash, title_hash),
            ).fetchone()
            if existing is not None:
                return False
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO articles
                    (url, url_hash, canonical_url_hash, title, title_hash, source, summary, published_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    canonical_url,
                    url_hash,
                    url_hash,
                    title.strip(),
                    title_hash,
                    source.strip(),
                    summary.strip(),
                    published_at.strip(),
                ),
            )
            return cur.rowcount == 1

    def get_next_pending_article(self) -> dict[str, Any] | None:
        """Retorna o artigo pendente com maior relevância; ID desempata."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM articles WHERE status = 'pending' ORDER BY viral_score DESC, id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def list_pending_articles_for_scoring(self) -> list[dict[str, Any]]:
        """Lista todos os artigos pendentes com resumo para atualização do ranking."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, url, title, summary, published_at, created_at,
                       viral_score, viral_signals_json
                FROM articles
                WHERE status = 'pending'
                ORDER BY id DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_article_status(self, article_id: int, status: str) -> None:
        """Atualiza o status de processamento de um artigo."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE articles SET status = ? WHERE id = ?",
                (status, article_id),
            )

    def set_article_viral_score(
        self,
        article_id: int,
        score: float,
        signals: dict[str, Any] | None = None,
    ) -> None:
        """Persists a bounded score and compact, non-content engagement signals."""
        numeric_score = float(score)
        if not math.isfinite(numeric_score):
            raise ValueError("viral_score deve ser um número finito")
        safe_score = max(0.0, min(100.0, numeric_score))
        signals_json = json.dumps(signals or {}, ensure_ascii=False, separators=(",", ":"))
        updated_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE articles
                SET viral_score = ?, viral_signals_json = ?, viral_score_updated_at = ?
                WHERE id = ?
                """,
                (safe_score, signals_json, updated_at, int(article_id)),
            )

    def save_post(
        self,
        article_id: int,
        titulo: str,
        gancho: str,
        corpo: str,
        status: str,
        preflight_ok: bool,
        output_path: str,
        short_social: str = "",
    ) -> int:
        """Registra o rascunho gerado e retorna o ID criado."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posts (
                    article_id, titulo, gancho, corpo, status, preflight_ok, output_path, short_social
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    article_id, titulo, gancho, corpo, status,
                    1 if preflight_ok else 0, output_path, short_social.strip(),
                ),
            )
            return int(cur.lastrowid)

    def update_post_publication_status(
        self,
        post_id: int,
        platform: str,
        status: str,
        external_post_id: str = "",
        error: str = "",
    ) -> None:
        """Persist a minimal per-network receipt without storing credentials or response bodies."""
        clean_platform = platform.strip().lower()
        if not clean_platform:
            raise ValueError("A plataforma de publicação é obrigatória.")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT publication_status_json FROM posts WHERE id = ?",
                (int(post_id),),
            ).fetchone()
            if row is None:
                return
            try:
                results = json.loads(str(row["publication_status_json"] or "{}"))
            except (TypeError, ValueError):
                results = {}
            if not isinstance(results, dict):
                results = {}
            results[clean_platform] = {
                "status": status.strip().lower(),
                "post_id": external_post_id.strip()[:300],
                "error": error.strip()[:200],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            conn.execute(
                "UPDATE posts SET publication_status_json = ? WHERE id = ?",
                (json.dumps(results, ensure_ascii=False, separators=(",", ":")), int(post_id)),
            )

    @staticmethod
    def _find_post_by_filename(conn: sqlite3.Connection, filename: str) -> sqlite3.Row | None:
        target_name = Path(filename).name
        rows = conn.execute(
            "SELECT id, article_id, status, output_path FROM posts WHERE output_path LIKE ? ORDER BY id DESC",
            (f"%{target_name}",),
        ).fetchall()
        return next(
            (r for r in rows if Path(r["output_path"]).name == target_name),
            None,
        )

    def is_output_already_processed(self, filename: str) -> bool:
        """Retorna True se o post ligado ao arquivo já foi publicado, rejeitado ou adiado."""
        with self._connect() as conn:
            match = self._find_post_by_filename(conn, filename)
            if match is None:
                return False
            if match["status"] in ("published", "rejected", "deferred"):
                return True
            art = conn.execute(
                "SELECT status FROM articles WHERE id = ?",
                (int(match["article_id"]),),
            ).fetchone()
            return bool(art and art["status"] in ("published", "rejected"))

    def get_state(self, key: str, default: str = "") -> str:
        """Lê um valor persistido da tabela `app_state`."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (key,),
            ).fetchone()
            return str(row["value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        """Grava ou atualiza um valor na tabela `app_state`."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def set_post_telegram_info(
        self,
        post_id: int,
        message_id: int,
        chat_id: str,
        status: str = "awaiting_telegram",
    ) -> None:
        """Associa `message_id`/`chat_id` do Telegram ao post e atualiza seu status."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE posts
                SET telegram_message_id = ?, telegram_chat_id = ?, status = ?
                WHERE id = ?
                """,
                (int(message_id), str(chat_id), status, int(post_id)),
            )

    def get_post(self, post_id: int) -> dict[str, Any] | None:
        """Retorna um post por ID com metadados do artigo de origem."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    p.*,
                    a.url AS article_url,
                    a.source AS article_source,
                    a.title AS article_title
                FROM posts p
                LEFT JOIN articles a ON a.id = p.article_id
                WHERE p.id = ?
                """,
                (int(post_id),),
            ).fetchone()
            return dict(row) if row else None

    def get_post_by_filename(self, filename: str) -> dict[str, Any] | None:
        """Busca o post mais recente associado ao nome de arquivo em `output/`."""
        with self._connect() as conn:
            match = self._find_post_by_filename(conn, filename)
            if match is None:
                return None
            row = conn.execute(
                """
                SELECT p.*, a.status AS article_status, a.viral_score, a.viral_signals_json
                FROM posts p
                LEFT JOIN articles a ON a.id = p.article_id
                WHERE p.id = ?
                """,
                (int(match["id"]),),
            ).fetchone()
            return dict(row) if row else None

    def update_post_fields(
        self,
        post_id: int,
        titulo: str,
        gancho: str,
        corpo: str,
        preflight_ok: bool,
    ) -> None:
        """Atualiza título, gancho, corpo e status de preflight de um post."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE posts
                SET titulo = ?, gancho = ?, corpo = ?, preflight_ok = ?
                WHERE id = ?
                """,
                (titulo, gancho, corpo, 1 if preflight_ok else 0, int(post_id)),
            )

    def update_post_status(
        self,
        post_id: int,
        post_status: str,
        article_status: str | None = None,
    ) -> None:
        """Atualiza status do post (e opcionalmente do artigo ligado) por `post_id`."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT article_id FROM posts WHERE id = ?",
                (int(post_id),),
            ).fetchone()
            if row is None:
                return
            conn.execute(
                "UPDATE posts SET status = ? WHERE id = ?",
                (post_status, int(post_id)),
            )
            if article_status is not None:
                conn.execute(
                    "UPDATE articles SET status = ? WHERE id = ?",
                    (article_status, int(row["article_id"])),
                )

    def list_deferred_posts(self) -> list[dict[str, Any]]:
        """Lista todos os posts com status `deferred` (Decidir Depois)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id,
                    p.article_id,
                    p.titulo,
                    p.gancho,
                    p.corpo,
                    p.status,
                    p.preflight_ok,
                    p.output_path,
                    p.telegram_message_id,
                    p.telegram_chat_id,
                    p.created_at,
                    a.url AS article_url,
                    a.source AS article_source
                FROM posts p
                LEFT JOIN articles a ON a.id = p.article_id
                WHERE p.status = 'deferred'
                ORDER BY p.id DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def sync_output_and_reconcile(
        self,
        output_dir: Path,
        promote_legacy_to_deferred: bool = True,
    ) -> dict[str, Any]:
        """Reconcilia `posts` no SQLite com os arquivos `.md` existentes em `output/`."""
        output_dir.mkdir(parents=True, exist_ok=True)
        existing_files = {
            p.name: p for p in output_dir.glob("*.md") if p.is_file()
        }
        removed_stale = 0
        marked_missing = 0
        promoted_deferred = 0
        imported_orphans = 0
        buttons_to_clear: list[tuple[str, int]] = []
        known_filenames: set[str] = set()

        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, article_id, status, output_path, telegram_chat_id, telegram_message_id FROM posts ORDER BY id DESC"
            ).fetchall()
            for row in rows:
                out_name = Path(row["output_path"] or "").name
                if out_name:
                    known_filenames.add(out_name)
                status = str(row["status"])
                msg_id = row["telegram_message_id"]
                chat_id = str(row["telegram_chat_id"] or "").strip()
                file_path = existing_files.get(out_name) if out_name else None

                if status in ("published", "rejected"):
                    if file_path is not None and file_path.is_file():
                        file_path.unlink(missing_ok=True)
                        removed_stale += 1
                    if msg_id and chat_id:
                        buttons_to_clear.append((chat_id, int(msg_id)))
                        conn.execute(
                            "UPDATE posts SET telegram_message_id = NULL WHERE id = ?",
                            (int(row["id"]),),
                        )
                    continue

                if status in ("awaiting_telegram", "deferred", "ready", "needs_review"):
                    if file_path is None:
                        conn.execute(
                            "UPDATE posts SET status = 'rejected' WHERE id = ?",
                            (int(row["id"]),),
                        )
                        marked_missing += 1
                        if msg_id and chat_id:
                            buttons_to_clear.append((chat_id, int(msg_id)))
                            conn.execute(
                                "UPDATE posts SET telegram_message_id = NULL WHERE id = ?",
                                (int(row["id"]),),
                            )
                    elif promote_legacy_to_deferred and status in ("ready", "needs_review"):
                        conn.execute(
                            "UPDATE posts SET status = 'deferred' WHERE id = ?",
                            (int(row["id"]),),
                        )
                        promoted_deferred += 1

            if promote_legacy_to_deferred:
                for fname, md_path in sorted(existing_files.items()):
                    if fname in known_filenames:
                        continue
                    raw = md_path.read_text(encoding="utf-8")
                    lines = raw.splitlines()
                    titulo = (
                        lines[0].lstrip("# ").strip()
                        if lines and lines[0].startswith("#")
                        else md_path.stem
                    )
                    body = raw.split("\n---\n", 1)[1].strip() if "\n---\n" in raw else raw.strip()
                    parts = body.split("\n\n", 1)
                    gancho = parts[0].strip() if parts else titulo
                    corpo = parts[1].strip() if len(parts) > 1 else body
                    synthetic_url = f"local-orphan://{fname}"
                    url_hash = self._hash_url(synthetic_url)
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO articles (url, url_hash, title, source, summary, status)
                        VALUES (?, ?, ?, 'output', '', 'processed')
                        """,
                        (synthetic_url, url_hash, titulo[:160]),
                    )
                    art_row = conn.execute(
                        "SELECT id FROM articles WHERE url_hash = ?",
                        (url_hash,),
                    ).fetchone()
                    if art_row:
                        conn.execute(
                            """
                            INSERT INTO posts (article_id, titulo, gancho, corpo, status, preflight_ok, output_path)
                            VALUES (?, ?, ?, ?, 'deferred', 1, ?)
                            """,
                            (int(art_row["id"]), titulo[:160], gancho, corpo, str(md_path)),
                        )
                        imported_orphans += 1

        return {
            "removed_stale_files": removed_stale,
            "marked_missing": marked_missing,
            "promoted_deferred": promoted_deferred,
            "imported_orphans": imported_orphans,
            "telegram_buttons_to_clear": buttons_to_clear,
        }

    def update_status_by_output_filename(
        self,
        filename: str,
        article_status: str,
        post_status: str | None = None,
    ) -> int | None:
        """Atualiza status do artigo (e opcionalmente do post) pelo nome do arquivo em output/."""
        with self._connect() as conn:
            match = self._find_post_by_filename(conn, filename)
            if match is None:
                return None

            article_id = int(match["article_id"])
            conn.execute(
                "UPDATE articles SET status = ? WHERE id = ?",
                (article_status, article_id),
            )
            if post_status is not None:
                conn.execute(
                    "UPDATE posts SET status = ? WHERE id = ?",
                    (post_status, int(match["id"])),
                )
            return article_id

    def get_stats(self) -> dict[str, int]:
        """Retorna contagens agregadas de artigos e posts no SQLite."""
        with self._connect() as conn:
            article_rows = conn.execute(
                "SELECT status, COUNT(*) AS total FROM articles GROUP BY status"
            ).fetchall()
            post_rows = conn.execute(
                "SELECT status, COUNT(*) AS total FROM posts GROUP BY status"
            ).fetchall()
        art_counts = {str(r["status"]): int(r["total"]) for r in article_rows}
        post_counts = {str(r["status"]): int(r["total"]) for r in post_rows}
        return {
            "articles_total": sum(art_counts.values()),
            "articles_pending": art_counts.get("pending", 0),
            "articles_processed": art_counts.get("processed", 0),
            "articles_skipped": art_counts.get("skipped", 0),
            "articles_error": art_counts.get("error", 0),
            "articles_published": art_counts.get("published", 0),
            "articles_rejected": art_counts.get("rejected", 0),
            "posts_total": sum(post_counts.values()),
            "posts_ready": post_counts.get("ready", 0),
            "posts_needs_review": post_counts.get("needs_review", 0),
            "posts_awaiting_telegram": post_counts.get("awaiting_telegram", 0),
            "posts_deferred": post_counts.get("deferred", 0),
            "posts_published": post_counts.get("published", 0),
            "posts_rejected": post_counts.get("rejected", 0),
        }

    def list_posts(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lista os posts mais recentes com metadados do artigo de origem."""
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    p.id,
                    p.article_id,
                    p.titulo,
                    p.gancho,
                    p.status,
                    p.preflight_ok,
                    p.output_path,
                    p.created_at,
                    a.url AS article_url,
                    a.source AS article_source
                FROM posts p
                LEFT JOIN articles a ON a.id = p.article_id
                ORDER BY p.id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_articles(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lista os artigos ingeridos mais recentes."""
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, url, title, source, summary, published_at, status, created_at,
                       viral_score, viral_signals_json, viral_score_updated_at
                FROM articles
                ORDER BY viral_score DESC, id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(r) for r in rows]
