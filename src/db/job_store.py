"""Fila persistente de execuções editoriais no SQLite."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.db.database import DEFAULT_DB_PATH


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    """Persistência de fila de jobs (`pending`, `running`, `completed`, `failed`)."""

    def __init__(self, path: Path = DEFAULT_DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL CHECK(status IN ('pending','running','completed','failed')),
                mode TEXT NOT NULL DEFAULT 'local',
                external_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT ''
            )"""
            )
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            if "mode" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN mode TEXT NOT NULL DEFAULT 'local'")
            if "external_id" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN external_id TEXT")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_external_id "
                "ON jobs(external_id) WHERE external_id IS NOT NULL"
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            journal_mode = "DELETE" if os.getenv("AWS_LAMBDA_FUNCTION_NAME") else "WAL"
            conn.execute(f"PRAGMA journal_mode={journal_mode};")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def enqueue(self, *, mode: str = "local", external_id: str | None = None) -> int:
        now = _now()
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO jobs(status, mode, external_id, created_at, updated_at) "
                "VALUES ('pending', ?, ?, ?, ?)",
                (mode, external_id, now, now),
            )
            return int(cursor.lastrowid)

    def enqueue_remote(self, external_id: str) -> tuple[int, bool]:
        """Enfileira um job remoto de forma idempotente pelo `external_id`.

        Retorna `(job_id, created)` onde `created=False` indica solicitação duplicada
        já registrada (`pending`, `running` ou `completed`).
        """
        now = _now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, status FROM jobs WHERE external_id = ?",
                (external_id,),
            ).fetchone()
            if row is not None:
                return int(row["id"]), False
            cursor = conn.execute(
                "INSERT INTO jobs(status, mode, external_id, created_at, updated_at) "
                "VALUES ('pending', 'aws', ?, ?, ?)",
                (external_id, now, now),
            )
            return int(cursor.lastrowid), True

    def get_by_external_id(self, external_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE external_id = ?",
                (external_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()
            return dict(row) if row else None

    def claim(self, job_id: int) -> bool:
        with self._connect() as conn:
            return (
                conn.execute(
                    "UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='pending'",
                    (_now(), int(job_id)),
                ).rowcount
                == 1
            )

    def finish(
        self,
        job_id: int,
        *,
        success: bool,
        message: str = "",
        allow_pending: bool = False,
    ) -> None:
        allowed = "('pending','running')" if allow_pending else "('running')"
        with self._connect() as conn:
            conn.execute(
                f"UPDATE jobs SET status=?, message=?, updated_at=? WHERE id=? AND status IN {allowed}",
                ("completed" if success else "failed", message, _now(), int(job_id)),
            )

    def recover_interrupted(self) -> list[int]:
        """Retorna pendências locais e marca execuções interrompidas para revisão."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status='failed', message=?, updated_at=? WHERE status='running'",
                ("Execução interrompida. Revise antes de repetir o envio.", _now()),
            )
            return [
                int(row[0])
                for row in conn.execute(
                    "SELECT id FROM jobs WHERE status='pending' AND mode='local' ORDER BY id"
                ).fetchall()
            ]
