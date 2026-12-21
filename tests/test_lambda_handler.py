"""Regressions for Lambda state persistence and HTTP request handling."""

from __future__ import annotations

import importlib
import sqlite3
from pathlib import Path


def _lambda_module(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(tmp_path))
    module = importlib.import_module("src.lambda_handler")
    module.STATE_DIR = tmp_path
    return module


def test_lambda_persists_mutations_and_worker_but_not_http_reads(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    uploads: list[str] = []
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: uploads.append("sync"))
    monkeypatch.setattr(module, "_asgi_handler", lambda _event, _context: {"statusCode": 200})

    module.handler({"requestContext": {"http": {"method": "GET"}}}, None)
    module.handler({"requestContext": {"http": {"method": "POST"}}}, None)

    class FakeDatabase:
        def get_state(self, _key: str) -> str:
            return "queued"

        def set_state(self, _key: str, _value: str) -> None:
            pass

    monkeypatch.setattr(module, "Database", FakeDatabase)
    monkeypatch.setattr(module, "run_pipeline", lambda **_kwargs: None)
    module.handler({"newpostdin_worker": "run_pipeline", "update_id": 7}, None)

    assert uploads == ["sync", "sync"]


def test_lambda_s3_snapshot_checkpoints_sqlite_and_omits_wal_files(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    database_path = tmp_path / "data" / "newpostdin.db"
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("CREATE TABLE sample (value TEXT)")
    connection.execute("INSERT INTO sample VALUES ('persisted')")
    connection.commit()
    connection.close()

    class FakePaginator:
        def paginate(self, **_kwargs):
            return [{"Contents": []}]

    class FakeS3:
        uploaded: list[str] = []

        def get_paginator(self, _operation: str) -> FakePaginator:
            return FakePaginator()

        def upload_file(self, _source: str, _bucket: str, key: str, **_kwargs) -> None:
            self.uploaded.append(key)

        def delete_objects(self, **_kwargs) -> None:
            pass

    client = FakeS3()
    monkeypatch.setattr(module, "STATE_BUCKET", "test-bucket")
    monkeypatch.setattr(module, "_s3_client", lambda: client)
    module._sync_to_s3()

    assert client.uploaded == ["newpostdin/state/data/newpostdin.db"]
    connection = sqlite3.connect(database_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        assert connection.execute("SELECT value FROM sample").fetchone()[0] == "persisted"
    finally:
        connection.close()


def test_database_uses_delete_journal_mode_in_lambda(monkeypatch, tmp_path: Path) -> None:
    from src.db.database import Database

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-test")
    database = Database(tmp_path / "lambda.db")
    connection = sqlite3.connect(database.db_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    finally:
        connection.close()
