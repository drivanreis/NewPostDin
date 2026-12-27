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
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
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


def test_lambda_returns_busy_for_http_and_retries_busy_worker(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: (_ for _ in ()).throw(AssertionError("must not sync")))

    response = module.handler({"requestContext": {"http": {"method": "GET"}}}, None)

    assert response["statusCode"] == 503
    assert response["headers"]["retry-after"] == "5"
    try:
        module.handler({"newpostdin_worker": "run_pipeline", "update_id": 8}, None)
    except RuntimeError as exc:
        assert "retry" in str(exc).lower()
    else:
        raise AssertionError("Busy worker invocation must fail for Lambda async retry")


def test_lambda_serves_static_assets_without_acquiring_state_lock(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    monkeypatch.setattr(
        module,
        "_try_acquire_state_lock",
        lambda *_args: (_ for _ in ()).throw(AssertionError("static assets must bypass lock")),
    )
    monkeypatch.setattr(
        module,
        "_sync_from_s3",
        lambda: (_ for _ in ()).throw(AssertionError("static assets must not sync S3")),
    )
    monkeypatch.setattr(module, "_asgi_handler", lambda _event, _context: {"statusCode": 200})

    for method in ("GET", "HEAD"):
        res = module.handler(
            {"requestContext": {"http": {"method": method}}, "rawPath": "/static/app.js"},
            None,
        )
        assert res["statusCode"] == 200


def test_dynamodb_lock_uses_monotonic_version_and_conditional_release(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    calls: list[dict] = []

    class FakeTable:
        def update_item(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("ReturnValues") == "ALL_NEW":
                return {"Attributes": {"lock_version": 3}}
            return {}

    class FakeDynamoDB:
        def Table(self, _name: str) -> FakeTable:
            return FakeTable()

    monkeypatch.setattr(module, "LOCK_TABLE", "state-lock-test")
    monkeypatch.setattr(module.boto3, "resource", lambda _name: FakeDynamoDB())

    version = module._try_acquire_state_lock("owner-a", 960)
    assert version == 3
    module._assert_state_lock("owner-a", version, 960)
    module._release_state_lock("owner-a", version)

    assert len(calls) == 3
    assert "if_not_exists(lock_version" in calls[0]["UpdateExpression"]
    assert "lock_owner = :owner" in calls[1]["ConditionExpression"]
    assert calls[2]["ConditionExpression"] == "lock_owner = :owner AND lock_version = :version"
    assert calls[2]["ExpressionAttributeValues"][":version"] == 3


def test_expired_lock_aborts_s3_publish_and_still_releases(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 4)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: calls.append("download"))
    monkeypatch.setattr(
        module,
        "_assert_state_lock",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("lock expired")),
    )
    monkeypatch.setattr(module, "_sync_to_s3", lambda: calls.append("upload"))
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: calls.append("release"))
    monkeypatch.setattr(module, "_asgi_handler", lambda *_args: {"statusCode": 200})

    try:
        module.handler({"requestContext": {"http": {"method": "POST"}}, "rawPath": "/api/env"}, None)
    except RuntimeError as exc:
        assert "expired" in str(exc)
    else:
        raise AssertionError("A stale lock must abort the S3 snapshot")

    assert calls == ["download", "release"]


def test_completed_worker_update_is_idempotent(monkeypatch, tmp_path: Path) -> None:
    module = _lambda_module(monkeypatch, tmp_path)
    uploads: list[str] = []
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 5)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: uploads.append("sync"))

    class CompletedDatabase:
        def get_state(self, _key: str) -> str:
            return "completed"

    monkeypatch.setattr(module, "Database", CompletedDatabase)
    monkeypatch.setattr(module, "run_pipeline", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("duplicate run")))

    result = module.handler({"newpostdin_worker": "run_pipeline", "update_id": 9}, None)

    assert result == {"ok": True, "duplicate": True}
    assert uploads == ["sync"]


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
