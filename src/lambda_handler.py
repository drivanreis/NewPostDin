"""Adaptador AWS Lambda para FastAPI e tarefa assíncrona do pipeline."""

from __future__ import annotations

import os
import sqlite3
import shutil
import logging
import time
import uuid
from pathlib import Path
from typing import Any

if not (os.getenv("NEWPOSTDIN_STATE_DIR") or "").strip():
    os.environ["NEWPOSTDIN_STATE_DIR"] = "/tmp/newpostdin"

import boto3
from botocore.exceptions import ClientError
from dotenv import dotenv_values
from mangum import Mangum

from src.agent.healthcheck import install_secret_log_filter, sanitize_secrets
from src.db.database import Database
from src.db.job_store import JobStore
from src.pipeline import run_pipeline
from src.web.app import app
from src.web.services import _ENV_KEY_SET

STATE_DIR = Path(os.environ["NEWPOSTDIN_STATE_DIR"])
STATE_BUCKET = os.getenv("NEWPOSTDIN_STATE_BUCKET", "").strip()
LOCK_TABLE = os.getenv("NEWPOSTDIN_LOCK_TABLE", "").strip()
STATE_PREFIX = "newpostdin/state/"
_asgi_handler = Mangum(app, lifespan="auto")
_logger = logging.getLogger(__name__)


def _try_acquire_state_lock(owner: str, lease_seconds: int) -> int | None:
    if not LOCK_TABLE:
        raise RuntimeError("NEWPOSTDIN_LOCK_TABLE nao configurado.")
    now = int(time.time())
    table = boto3.resource("dynamodb").Table(LOCK_TABLE)
    try:
        response = table.update_item(
            Key={"lock_id": "newpostdin-state"},
            UpdateExpression=(
                "SET lock_owner = :owner, lock_expires_at = :expires, "
                "lock_version = if_not_exists(lock_version, :zero) + :one"
            ),
            ConditionExpression=(
                "attribute_not_exists(lock_owner) OR lock_owner = :empty "
                "OR lock_expires_at < :now"
            ),
            ExpressionAttributeValues={
                ":owner": owner,
                ":empty": "",
                ":expires": now + lease_seconds,
                ":now": now,
                ":zero": 0,
                ":one": 1,
            },
            ReturnValues="ALL_NEW",
        )
        return int(response["Attributes"]["lock_version"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return None
        raise


def _assert_state_lock(owner: str, version: int, lease_seconds: int) -> None:
    now = int(time.time())
    table = boto3.resource("dynamodb").Table(LOCK_TABLE)
    try:
        table.update_item(
            Key={"lock_id": "newpostdin-state"},
            UpdateExpression="SET lock_expires_at = :expires",
            ConditionExpression=(
                "lock_owner = :owner AND lock_version = :version "
                "AND lock_expires_at > :minimum"
            ),
            ExpressionAttributeValues={
                ":owner": owner,
                ":version": version,
                ":expires": now + lease_seconds,
                ":minimum": now + 10,
            },
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise RuntimeError("NewPostDin state lock expired or changed owner; refusing stale snapshot.") from exc
        raise


def _release_state_lock(owner: str, version: int) -> None:
    table = boto3.resource("dynamodb").Table(LOCK_TABLE)
    try:
        table.update_item(
            Key={"lock_id": "newpostdin-state"},
            UpdateExpression="SET lock_owner = :empty, lock_expires_at = :zero",
            ConditionExpression="lock_owner = :owner AND lock_version = :version",
            ExpressionAttributeValues={":owner": owner, ":version": version, ":empty": "", ":zero": 0},
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            _logger.warning("Falha ao liberar lock de estado: %s", exc.__class__.__name__)


def _s3_client():
    if not STATE_BUCKET:
        raise RuntimeError("NEWPOSTDIN_STATE_BUCKET nÃ£o configurado.")
    return boto3.client("s3")


def _clear_state_dir() -> None:
    if STATE_DIR.exists():
        shutil.rmtree(STATE_DIR)
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def _sync_env_from_state() -> int:
    """Sincroniza apenas chaves permitidas do `.env` restaurado do S3 para `os.environ`."""
    env_path = STATE_DIR / ".env"
    if not env_path.is_file():
        return 0
    values = dotenv_values(env_path)
    synced = 0
    for key in _ENV_KEY_SET:
        if key not in values:
            continue
        raw = values.get(key)
        clean = "" if raw is None else str(raw).strip()
        if clean:
            os.environ[key] = clean
        else:
            os.environ.pop(key, None)
        synced += 1
    return synced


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
            if os.name == "posix" and relative == ".env":
                os.chmod(target, 0o600)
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
    if ".env" in found:
        synced_keys = _sync_env_from_state()
        _logger.info(
            "Snapshot S3 restaurado: bucket=%s prefix=%s env_file=present synced_keys=%d",
            STATE_BUCKET,
            STATE_PREFIX,
            synced_keys,
        )
    else:
        _logger.warning(
            "Snapshot S3 restaurado sem %s.env (bucket=%s); usando apenas variáveis de ambiente.",
            STATE_PREFIX,
            STATE_BUCKET,
        )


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
    install_secret_log_filter()
    is_worker = event.get("newpostdin_worker") == "run_pipeline"
    request_context = event.get("requestContext") or {}
    http = request_context.get("http") or {}
    method = str(http.get("method") or event.get("httpMethod") or "").upper()
    path = str(event.get("rawPath") or event.get("path") or "")
    # Static assets do not read or mutate the persisted application snapshot.
    # Serving them outside the state lock lets the browser load its JavaScript
    # and styles while another invocation is handling a stateful request.
    if not is_worker and method in {"GET", "HEAD"} and path.startswith("/static/"):
        return _asgi_handler(event, context)

    owner = str(getattr(context, "aws_request_id", "") or uuid.uuid4().hex)
    lease_seconds = 960  # Lambda timeout is 900s; the lease outlives any running invocation.
    lock_version = _try_acquire_state_lock(owner, lease_seconds)
    if lock_version is None:
        if is_worker:
            # Lambda retries asynchronous function errors; returning success here
            # would silently drop a queued pipeline event.
            raise RuntimeError("NewPostDin state is busy; retry the asynchronous worker event.")
        return {
            "statusCode": 503,
            "headers": {"content-type": "application/json", "retry-after": "5"},
            "body": '{"detail":"NewPostDin is processing another state change; retry shortly."}',
        }
    try:
        _sync_from_s3()
        if is_worker:
            update_id = int(event["update_id"])
            database = Database()
            db_path = getattr(database, "db_path", None)
            job_store = JobStore(db_path) if db_path else JobStore()
            raw_job_id = event.get("job_id")
            job_id: int | None = int(raw_job_id) if raw_job_id is not None else None
            if job_id is None:
                existing_job = job_store.get_by_external_id(f"aws:{update_id}")
                if existing_job is not None:
                    job_id = int(existing_job["id"])

            state_key = f"telegram_pipeline_update_{update_id}"
            job_row = job_store.get_job(job_id) if job_id is not None else None
            if database.get_state(state_key).strip() == "completed" or (
                job_row is not None and job_row.get("status") == "completed"
            ):
                _logger.info("Worker update_id=%s já concluído; ignorando duplicata.", update_id)
                return {"ok": True, "duplicate": True}

            # A failed job needs a new request after reviewing possible external effects.
            if job_id is not None and not job_store.claim(job_id):
                _logger.info("Worker update_id=%s job_id=%s indisponível; ignorando duplicata.", update_id, job_id)
                return {"ok": True, "duplicate": True}

            started = time.perf_counter()
            database.set_state(state_key, "running")
            database.set_state("telegram_pipeline_active", f"running:{update_id}")
            database.set_state("telegram_pipeline_active_at", str(int(time.time())))
            database.set_state("telegram_pipeline_last_error", "")
            _logger.info("Worker iniciado: update_id=%s job_id=%s state_dir=%s", update_id, job_id, STATE_DIR)
            try:
                output = run_pipeline(dry_run=False, wait_review=False, send_telegram=True)
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                error_summary = sanitize_secrets(f"{exc.__class__.__name__}: {exc}")[:300]
                if job_id is not None:
                    job_store.finish(job_id, success=False, message=error_summary, allow_pending=True)
                database.set_state(state_key, "failed")
                database.set_state("telegram_pipeline_active", "failed")
                database.set_state("telegram_pipeline_last_error", error_summary)
                _logger.error(
                    "Worker falhou: update_id=%s job_id=%s duration_ms=%d erro=%s",
                    update_id,
                    job_id,
                    duration_ms,
                    error_summary,
                )
                raise
            duration_ms = int((time.perf_counter() - started) * 1000)
            output_name: str | None = None
            if isinstance(output, Path):
                output_name = output.name
            elif isinstance(output, (list, tuple)):
                output_name = next(
                    (item.name for item in output if isinstance(item, Path)), None
                )
            if job_id is not None:
                job_store.finish(
                    job_id,
                    success=True,
                    message=output_name or "Concluído sem novos artigos.",
                    allow_pending=True,
                )
            database.set_state(state_key, "completed")
            database.set_state("telegram_pipeline_active", "completed")
            database.set_state("telegram_pipeline_last_error", "")
            _logger.info(
                "Worker concluído: update_id=%s job_id=%s duration_ms=%d output=%s",
                update_id,
                job_id,
                duration_ms,
                output_name or "none",
            )
            return {"ok": True, "completed": True}
        return _asgi_handler(event, context)
    finally:
        try:
            if is_worker or (
                method in {"POST", "PUT", "PATCH", "DELETE"}
                and path not in {"/login", "/logout"}
            ):
                _assert_state_lock(owner, lock_version, lease_seconds)
                _sync_to_s3()
        finally:
            _release_state_lock(owner, lock_version)
