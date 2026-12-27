"""Testes de resiliência da fila persistente (JobStore) local e remota AWS (#6)."""

from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path

from botocore.exceptions import ClientError

from src.db.database import Database
from src.db.job_store import JobStore


def test_job_store_lifecycle_and_recovery_ignores_remote_jobs(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.db")

    running_local = store.enqueue(mode="local")
    assert store.claim(running_local) is True
    pending_local = store.enqueue(mode="local")
    remote_id, created = store.enqueue_remote("aws:555")
    assert created is True

    # Remote duplicate must not create a second row.
    remote_dup, created_dup = store.enqueue_remote("aws:555")
    assert created_dup is False
    assert remote_dup == remote_id

    resumable = store.recover_interrupted()
    assert resumable == [pending_local]
    assert store.get_job(running_local)["status"] == "failed"
    assert store.get_job(pending_local)["status"] == "pending"
    assert store.get_job(remote_id)["status"] == "pending"


def test_pipeline_manager_resume_pending_executes_local_queue(monkeypatch, tmp_path: Path) -> None:
    import src.db.job_store as job_store_mod
    import src.web.services as svc

    db_path = tmp_path / "resume.db"
    monkeypatch.setattr(job_store_mod, "DEFAULT_DB_PATH", db_path)
    store = JobStore(db_path)
    job_id = store.enqueue(mode="local")

    manager = svc.PipelineManager()
    monkeypatch.setattr(svc, "run_pipeline", lambda **_kwargs: tmp_path / "post.md")
    (tmp_path / "post.md").write_text("# Post\n", encoding="utf-8")

    # Wait synchronously via _process_jobs to avoid background thread race in test.
    pending = store.recover_interrupted()
    assert pending == [job_id]
    manager._running = True
    manager._process_jobs(store, pending)

    assert manager.get_state()["running"] is False
    assert manager.get_state()["status"] == "success"
    assert store.get_job(job_id)["status"] == "completed"


def test_aws_enqueue_and_worker_sync_job_store_without_duplicates(monkeypatch, tmp_path: Path) -> None:
    import src.lambda_handler as module
    import src.web.app as web_app

    db_path = tmp_path / "aws_jobs.db"
    db = Database(db_path)
    store = JobStore(db_path)

    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setattr(web_app, "JobStore", lambda *_args, **_kwargs: store)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    invocations: list[dict] = []

    class FakeLambdaClient:
        def invoke(self, **kwargs):
            invocations.append(kwargs)
            return {"StatusCode": 202}

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda _service, region_name=None: FakeLambdaClient()),
    )

    first = web_app._enqueue_telegram_pipeline(701)
    assert first["status"] == "queued"
    job_id = first["job_id"]
    assert len(invocations) == 1
    assert json.loads(invocations[0]["Payload"]) == {
        "newpostdin_worker": "run_pipeline",
        "update_id": 701,
    }
    assert store.get_job(job_id)["status"] == "pending"

    # Duplicate update_id (even if app_state were cleared) must not re-invoke Lambda.
    db.set_state("telegram_pipeline_update_701", "")
    db.set_state("telegram_pipeline_active", "")
    dup = web_app._enqueue_telegram_pipeline(701)
    assert dup["duplicate"] is True
    assert len(invocations) == 1

    # Worker executes and completes the job.
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(module, "Database", lambda: db)
    monkeypatch.setattr(module, "JobStore", lambda *_args, **_kwargs: store)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: None)

    runs = 0

    def fake_pipeline(**_kwargs):
        nonlocal runs
        runs += 1
        return tmp_path / "out.md"

    monkeypatch.setattr(module, "run_pipeline", fake_pipeline)
    res = module.handler({"newpostdin_worker": "run_pipeline", "update_id": 701}, None)
    assert res == {"ok": True, "completed": True}
    assert runs == 1
    assert store.get_job(job_id)["status"] == "completed"

    # Duplicate worker delivery must not re-run pipeline.
    res_dup = module.handler({"newpostdin_worker": "run_pipeline", "update_id": 701}, None)
    assert res_dup == {"ok": True, "duplicate": True}
    assert runs == 1


def test_aws_enqueue_failure_marks_job_failed(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app

    db_path = tmp_path / "aws_fail.db"
    db = Database(db_path)
    store = JobStore(db_path)

    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setattr(web_app, "JobStore", lambda *_args, **_kwargs: store)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    class DeniedLambdaClient:
        def invoke(self, **_kwargs):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                "Invoke",
            )

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda _service, region_name=None: DeniedLambdaClient()),
    )

    try:
        web_app._enqueue_telegram_pipeline(808)
    except web_app._PipelineEnqueueError:
        pass
    else:
        raise AssertionError("Expected _PipelineEnqueueError")

    row = store.get_by_external_id("aws:808")
    assert row is not None
    assert row["status"] == "failed"
    assert "AccessDeniedException" in row["message"]


def test_worker_does_not_repeat_running_or_failed_jobs(monkeypatch, tmp_path: Path) -> None:
    import src.lambda_handler as module

    db = Database(tmp_path / "duplicate.db")
    store = JobStore(db.db_path)
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(module, "Database", lambda: db)
    monkeypatch.setattr(module, "JobStore", lambda *_args, **_kwargs: store)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: None)
    def unexpected_pipeline(**_kwargs):
        raise AssertionError("Job não deve executar novamente")

    monkeypatch.setattr(module, "run_pipeline", unexpected_pipeline)

    for update_id, status in ((901, "running"), (902, "failed")):
        job_id, _ = store.enqueue_remote(f"aws:{update_id}")
        assert store.claim(job_id)
        if status == "failed":
            store.finish(job_id, success=False)
        result = module.handler({"newpostdin_worker": "run_pipeline", "update_id": update_id}, None)
        assert result == {"ok": True, "duplicate": True}
        assert store.get_job(job_id)["status"] == status
