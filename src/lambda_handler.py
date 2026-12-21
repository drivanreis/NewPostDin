"""Adaptador AWS Lambda para FastAPI e tarefa assíncrona do pipeline."""

from __future__ import annotations

import os
import sqlite3
import shutil
from pathlib import Path
from typing import Any

os.environ.setdefault("NEWPOSTDIN_STATE_DIR", "/tmp/newpostdin")

import boto3
from mangum import Mangum

from src.db.database import Database
from src.pipeline import run_pipeline
from src.web.app import app

STATE_DIR = Path(os.environ["NEWPOSTDIN_STATE_DIR"])
STATE_BUCKET = os.getenv("NEWPOSTDIN_STATE_BUCKET", "").strip()
STATE_PREFIX = "newpostdin/state/"
_asgi_handler = Mangum(app, lifespan="auto")


def _s3_client():
    if not STATE_BUCKET:
        raise RuntimeError("NEWPOSTDIN_STATE_BUCKET nÃ£o configurado.")
    return boto3.client("s3")


def _clear_state_dir() -> None:
    if STATE_DIR.exists():
        shutil.rmtree(STATE_DIR)
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _sync_from_s3() -> None:
    client = _s3_client()
    _clear_state_dir()
    paginator = client.get_paginator("list_objects_v2")
    found: set[str] = set()
    for page in paginator.paginate(Bucket=STATE_BUCKET, Prefix=STATE_PREFIX):
        for item in page.get("Contents", []):
            key = str(item["Key"])
            relative = key.removeprefix(STATE_PREFIX)
            if not relative:
                continue
            target = (STATE_DIR / relative).resolve()
            if STATE_DIR.resolve() not in target.parents:
                raise RuntimeError("Chave de estado S3 invÃ¡lida.")
            target.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(STATE_BUCKET, key, str(target))
            found.add(relative)

    packaged_config = Path(__file__).resolve().parents[1] / "config"
    for source in packaged_config.glob("*"):
        relative = f"config/{source.name}"
        if source.is_file() and relative not in found:
            target = STATE_DIR / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    (STATE_DIR / "data").mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "output").mkdir(parents=True, exist_ok=True)


def _sync_to_s3() -> None:
    database_path = STATE_DIR / "data" / "newpostdin.db"
    if database_path.exists():
        connection = sqlite3.connect(database_path)
        try:
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint and int(checkpoint[0]) != 0:
                raise RuntimeError("SQLite WAL checkpoint is busy; refusing an inconsistent S3 snapshot.")
            connection.execute("PRAGMA journal_mode=DELETE").fetchone()
        finally:
            connection.close()

    client = _s3_client()
    local_files = {
        path.relative_to(STATE_DIR).as_posix(): path
        for path in STATE_DIR.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and path.name not in {"newpostdin.db-wal", "newpostdin.db-shm"}
    }
    remote_keys: set[str] = set()
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=STATE_BUCKET, Prefix=STATE_PREFIX):
        remote_keys.update(str(item["Key"]) for item in page.get("Contents", []))

    for relative, path in local_files.items():
        client.upload_file(str(path), STATE_BUCKET, f"{STATE_PREFIX}{relative}", ExtraArgs={"ServerSideEncryption": "AES256"})
    retained = {f"{STATE_PREFIX}{relative}" for relative in local_files}
    stale = sorted(remote_keys - retained)
    for offset in range(0, len(stale), 1000):
        client.delete_objects(
            Bucket=STATE_BUCKET,
            Delete={"Objects": [{"Key": key} for key in stale[offset : offset + 1000]], "Quiet": True},
        )


def handler(event: dict[str, Any], context: Any) -> Any:
    """Restaura o estado S3, atende HTTP ou executa um job e persiste o estado."""
    _sync_from_s3()
    is_worker = event.get("newpostdin_worker") == "run_pipeline"
    request_context = event.get("requestContext") or {}
    http = request_context.get("http") or {}
    method = str(http.get("method") or event.get("httpMethod") or "").upper()
    try:
        if is_worker:
            update_id = int(event["update_id"])
            database = Database()
            state_key = f"telegram_pipeline_update_{update_id}"
            if database.get_state(state_key).strip() == "completed":
                return {"ok": True, "duplicate": True}
            run_pipeline(dry_run=False, wait_review=False, send_telegram=True)
            database.set_state(state_key, "completed")
            return {"ok": True, "completed": True}
        return _asgi_handler(event, context)
    finally:
        if is_worker or method in {"POST", "PUT", "PATCH", "DELETE"}:
            _sync_to_s3()
