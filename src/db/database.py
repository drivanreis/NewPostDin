"""Persistência SQLite para deduplicação de artigos RSS e registro de posts."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "newpostdin.db"


class Database:
    """Gerencia tabelas `articles` e `posts` em SQLite local."""

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    url_hash TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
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
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (article_id) REFERENCES articles(id)
                );
                """
            )

    @staticmethod
    def _hash_url(url: str) -> str:
        return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()

    def upsert_article(
        self,
        url: str,
        title: str,
        source: str = "",
        summary: str = "",
        published_at: str = "",
    ) -> bool:
        """Insere artigo se ainda não existir; retorna True se for novo."""
        url_clean = url.strip()
        url_hash = self._hash_url(url_clean)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO articles (url, url_hash, title, source, summary, published_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (url_clean, url_hash, title.strip(), source.strip(), summary.strip(), published_at.strip()),
            )
            return cur.rowcount == 1

    def get_next_pending_article(self) -> dict[str, Any] | None:
        """Retorna o artigo pendente mais recente."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM articles WHERE status = 'pending' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def mark_article_status(self, article_id: int, status: str) -> None:
        """Atualiza o status de processamento de um artigo."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE articles SET status = ? WHERE id = ?",
                (status, article_id),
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
    ) -> int:
        """Registra o rascunho gerado e retorna o ID criado."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posts (article_id, titulo, gancho, corpo, status, preflight_ok, output_path)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (article_id, titulo, gancho, corpo, status, 1 if preflight_ok else 0, output_path),
            )
            return int(cur.lastrowid)
