"""Regressions for AWS Lambda 'Executar Modo Real' pipeline flow."""

from __future__ import annotations

import importlib
import json
import sqlite3
import sys
import time
import types
from pathlib import Path

from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from src.db.database import Database


def _write_fake_env(state_dir: Path, content: str) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    env_path = state_dir / ".env"
    env_path.write_text(content, encoding="utf-8")
    return env_path


def test_healthcheck_uses_newpostdin_state_dir_when_root_env_missing(monkeypatch, tmp_path: Path) -> None:
    import src.agent.healthcheck as hc

    state_dir = tmp_path / "lambda-state"
    fake_key = "AIzaSyFakeGeminiKeyForUnitTest12345"
    _write_fake_env(state_dir, f"GEMINI_API_KEY={fake_key}\n")
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(hc, "PROJECT_ROOT", tmp_path / "packaged-task-no-env")
    monkeypatch.setattr(hc, "_test_api_connection", lambda api_key, model=None: None)

    masked = hc.run_gemini_healthcheck()

    assert masked == hc.mask_api_key(fake_key)


def test_healthcheck_accepts_env_vars_without_dotenv_file(monkeypatch, tmp_path: Path) -> None:
    import src.agent.healthcheck as hc

    empty_state = tmp_path / "empty-state"
    empty_state.mkdir()
    fake_key = "AIzaSyFakeGeminiEnvOnlyKey987654"
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(empty_state))
    monkeypatch.setenv("GEMINI_API_KEY", fake_key)
    monkeypatch.setattr(hc, "_test_api_connection", lambda api_key, model=None: None)

    masked = hc.run_gemini_healthcheck()

    assert masked == hc.mask_api_key(fake_key)


def test_healthcheck_reports_missing_env_and_key_when_neither_exists(monkeypatch, tmp_path: Path) -> None:
    import src.agent.healthcheck as hc

    empty_state = tmp_path / "empty-state"
    empty_state.mkdir()
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(empty_state))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    try:
        hc.run_gemini_healthcheck()
    except hc.HealthcheckError as exc:
        assert exc.etapa == 1
        assert str(empty_state / ".env") in str(exc)
    else:
        raise AssertionError("Expected HealthcheckError(1) when neither .env nor env var exists")


def test_linkedin_client_reads_token_from_state_dir(monkeypatch, tmp_path: Path) -> None:
    import src.publish.linkedin_client as li

    state_dir = tmp_path / "lambda-state"
    _write_fake_env(state_dir, "LINKEDIN_ACCESS_TOKEN=AQFakeLinkedInToken123456\n")
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("LINKEDIN_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(li, "PROJECT_ROOT", tmp_path / "packaged-task-no-env")

    assert li._resolve_token() == "AQFakeLinkedInToken123456"


def test_lambda_sync_env_from_state_refreshes_allowed_keys_only(monkeypatch, tmp_path: Path) -> None:
    module = importlib.import_module("src.lambda_handler")
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-prod-app")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyOldCachedValue123456")
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "AQOldTokenToClear123456")

    _write_fake_env(
        tmp_path,
        "GEMINI_API_KEY=AIzaSyNewSnapshotValue654321\n"
        "LINKEDIN_ACCESS_TOKEN=\n"
        "AWS_LAMBDA_FUNCTION_NAME=evil-override\n",
    )

    module._sync_env_from_state()

    import os

    assert os.getenv("GEMINI_API_KEY") == "AIzaSyNewSnapshotValue654321"
    assert os.getenv("LINKEDIN_ACCESS_TOKEN") is None
    assert os.getenv("AWS_LAMBDA_FUNCTION_NAME") == "newpostdin-prod-app"


def test_lambda_worker_records_running_completed_and_sanitized_failure(monkeypatch, tmp_path: Path) -> None:
    module = importlib.import_module("src.lambda_handler")
    import src.web.app as web_app

    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: None)

    db = Database(tmp_path / "data" / "newpostdin.db")
    monkeypatch.setattr(module, "Database", lambda: db)
    monkeypatch.setattr(web_app, "Database", lambda: db)

    secret_token = "123456789:AAFakeTelegramSecretTokenXYZ"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret_token)

    def failing_pipeline(**_kwargs):
        raise RuntimeError(f"Telegram failed for https://api.telegram.org/bot{secret_token}/sendMessage")

    monkeypatch.setattr(module, "run_pipeline", failing_pipeline)

    try:
        module.handler({"newpostdin_worker": "run_pipeline", "update_id": 41}, None)
    except RuntimeError:
        pass
    else:
        raise AssertionError("Worker must propagate pipeline failure")

    assert db.get_state("telegram_pipeline_update_41") == "failed"
    assert db.get_state("telegram_pipeline_active") == "failed"
    last_error = db.get_state("telegram_pipeline_last_error")
    assert secret_token not in last_error
    assert "RuntimeError" in last_error
    failed_panel_status = web_app._pipeline_status()
    assert failed_panel_status["running"] is False
    assert failed_panel_status["status"] == "error"
    assert "RuntimeError" in failed_panel_status["last_message"]

    monkeypatch.setattr(module, "run_pipeline", lambda **_kwargs: tmp_path / "post.md")
    result = module.handler({"newpostdin_worker": "run_pipeline", "update_id": 42}, None)
    assert result == {"ok": True, "completed": True}
    assert db.get_state("telegram_pipeline_update_42") == "completed"
    assert db.get_state("telegram_pipeline_active") == "completed"
    assert db.get_state("telegram_pipeline_last_error") == ""
    completed_panel_status = web_app._pipeline_status()
    assert completed_panel_status["running"] is False
    assert completed_panel_status["status"] == "success"


def test_lambda_worker_runs_rss_draft_and_telegram_review_to_completion(
    monkeypatch, tmp_path: Path
) -> None:
    """Exercise the worker's real return shape after simulated RSS/Gemini/Telegram stages."""
    import src.pipeline as pipeline
    import src.ingest.ingestion_service as ingestion_service
    import src.review.telegram_bot as telegram
    from src.agent.prompts import RascunhoIA
    from src.db.job_store import JobStore
    from src.ingest.rss_fetcher import ExtractedArticle, FeedItem, FeedResult
    from src.validators.preflight import PreflightResult

    module = importlib.import_module("src.lambda_handler")
    state_dir = tmp_path / "lambda-state"
    output_dir = tmp_path / "output"
    feeds_path = tmp_path / "config" / "feeds.yaml"
    feeds_path.parent.mkdir(parents=True)
    feeds_path.write_text(
        "feeds:\n  - name: TestFeed\n    url: https://feed.example/rss.xml\n    enabled: true\n",
        encoding="utf-8",
    )
    db = Database(tmp_path / "data" / "newpostdin.db")
    monkeypatch.setattr(module, "STATE_DIR", state_dir)
    monkeypatch.setattr(module, "Database", lambda: db)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_sync_from_s3", lambda: None)
    monkeypatch.setattr(module, "_sync_to_s3", lambda: None)

    title = "Falha crítica corrigida em serviço de infraestrutura"
    article_url = "https://news.example/critical-fix"
    feed_result = FeedResult(
        feed_url="https://feed.example/rss.xml",
        items=[
            FeedItem(
                title=title,
                url=article_url,
                summary="Uma correção aborda uma falha crítica em serviço de infraestrutura.",
                source="TestFeed",
            )
        ],
    )
    monkeypatch.setattr(pipeline, "run_all_healthchecks", lambda: None)
    monkeypatch.setattr(pipeline, "Database", lambda: db)
    monkeypatch.setattr(ingestion_service, "fetch_feed_with_cache", lambda *_args, **_kwargs: feed_result)
    original_ingest = pipeline.step_1_ingest
    monkeypatch.setattr(
        pipeline,
        "step_1_ingest",
        lambda database: original_ingest(database, feeds_path, engagement_fetcher=lambda: []),
    )

    extracted_urls: list[str] = []
    extracted = ExtractedArticle(
        url=article_url,
        final_url=article_url,
        dominio="news.example",
        titulo=title,
        descricao=feed_result.items[0].summary,
        texto="A correção trata uma falha crítica e reduz o risco operacional. " * 4,
    )
    monkeypatch.setattr(
        pipeline,
        "step_2_extract",
        lambda url, **_kwargs: extracted_urls.append(url) or extracted,
    )
    monkeypatch.setattr(
        pipeline,
        "evaluate_article_filter",
        lambda *_args: types.SimpleNamespace(approved=True, reason="teste"),
    )
    generated_urls: list[str] = []
    draft = RascunhoIA(
        titulo="Correção crítica de infraestrutura",
        gancho="Uma correção rápida pode reduzir um risco operacional importante.",
        corpo="A atualização corrige uma falha crítica e ajuda a limitar o impacto nos serviços.",
        por_que_funciona="Conecta a correção técnica à continuidade dos serviços.",
        hashtags=["Infraestrutura"],
    )
    monkeypatch.setattr(
        pipeline,
        "step_3_generate",
        lambda article, **_kwargs: generated_urls.append(article.final_url) or draft,
    )
    monkeypatch.setattr(
        pipeline,
        "step_4_validate",
        lambda candidate, **_kwargs: (candidate, [], PreflightResult(liberado=True)),
    )
    original_export = pipeline.step_5_export
    monkeypatch.setattr(
        pipeline,
        "step_5_export",
        lambda database, article_id, candidate, warnings, preflight: original_export(
            database, article_id, candidate, warnings, preflight, output_dir=output_dir
        ),
    )

    telegram_calls: list[dict] = []
    monkeypatch.setattr(telegram, "_load_telegram_config", lambda: ("fake-token", "owner-chat"))

    def fake_telegram_call(_client, _token, method, payload, timeout_s=15.0):
        telegram_calls.append({"method": method, "payload": payload, "timeout_s": timeout_s})
        return {"ok": True, "result": {"message_id": 777}}

    monkeypatch.setattr(telegram, "_tg_call", fake_telegram_call)
    monkeypatch.setattr(module, "run_pipeline", pipeline.run_pipeline)

    store = JobStore(db.db_path)
    job_id, created = store.enqueue_remote("aws:501")
    assert created is True

    result = module.handler(
        {"newpostdin_worker": "run_pipeline", "update_id": 501, "job_id": job_id}, None
    )

    assert result == {"ok": True, "completed": True}
    assert extracted_urls == [article_url]
    assert generated_urls == [article_url]
    assert db.get_state("telegram_pipeline_update_501") == "completed"
    assert db.get_state("telegram_pipeline_active") == "completed"
    completed_job = store.get_job(job_id)
    assert completed_job is not None
    assert completed_job["status"] == "completed"
    post = db.get_post_by_filename(completed_job["message"])
    assert post is not None
    assert post["status"] == "awaiting_telegram"
    assert post["telegram_message_id"] == 777
    assert post["telegram_chat_id"] == "owner-chat"
    assert telegram_calls[0]["method"] == "sendMessage"
    assert "Uma correção rápida" in telegram_calls[0]["payload"]["text"]
    assert any(
        button["callback_data"].startswith("approve_all:")
        for row in telegram_calls[0]["payload"]["reply_markup"]["inline_keyboard"]
        for button in row
    )
    import src.web.app as web_app

    monkeypatch.setattr(web_app, "Database", lambda: db)
    panel_status = web_app._pipeline_status()
    assert panel_status["running"] is False
    assert panel_status["status"] == "success"


def test_dashboard_polls_queued_aws_pipeline_until_terminal_status() -> None:
    app_js = (Path(__file__).resolve().parents[1] / "src/web/static/app.js").read_text(
        encoding="utf-8"
    )
    banner_update = app_js.split("function updatePipelineBanner", 1)[1].split(
        "function renderSimulationPreview", 1
    )[0]
    poller = app_js.split("function ensurePipelinePolling", 1)[1].split("\n}", 1)[0]

    assert "ensurePipelinePolling(pipeline);" in banner_update
    assert "if (!pipeline.running || state.pollTimer) return;" in poller
    assert "pipeline.poll_logs === false ? 5000 : 700" in poller
    assert "setInterval(pollLogsOnce, intervalMs)" in poller


def test_enqueue_uses_region_tracks_queued_busy_and_recovers_stale_state(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app

    db = Database(tmp_path / "queue.db")
    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("APP_REQUIRE_AUTH", raising=False)

    created_clients: list[dict] = []

    class FakeLambdaClient:
        def invoke(self, **kwargs):
            created_clients[-1]["invoke"] = kwargs
            return {"StatusCode": 202}

    fake_boto3 = types.SimpleNamespace(
        client=lambda service, region_name=None: (
            created_clients.append({"service": service, "region_name": region_name})
            or FakeLambdaClient()
        )
    )
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)

    queued = web_app._enqueue_telegram_pipeline(101)
    assert queued["status"] == "queued"
    assert queued["running"] is True
    assert queued["poll_logs"] is False
    assert "enfileirada" in queued["last_message"].lower()
    assert created_clients[0]["region_name"] == "us-east-1"
    assert json.loads(created_clients[0]["invoke"]["Payload"]) == {
        "newpostdin_worker": "run_pipeline",
        "update_id": 101,
    }
    assert web_app._pipeline_status()["status"] == "queued"

    busy = web_app._enqueue_telegram_pipeline(102)
    assert busy["status"] == "busy"
    assert busy["running"] is True

    # Simulate a dead worker stuck in queued/running past the 960s lease.
    db.set_state("telegram_pipeline_active_at", str(int(time.time()) - 1000))
    assert web_app._pipeline_status()["status"] == "error"
    recovered = web_app._enqueue_telegram_pipeline(103)
    assert recovered["status"] == "queued"
    assert recovered["update_id"] == 103


def test_database_closes_sqlite_connection_after_context(tmp_path: Path, monkeypatch) -> None:
    import src.db.database as database_module

    db = Database(tmp_path / "connection-close.db")
    original_connect = sqlite3.connect
    tracked: list[dict[str, bool]] = []

    class TrackedConnection:
        def __init__(self, connection: sqlite3.Connection) -> None:
            self.connection = connection
            self.state = {"closed": False}
            tracked.append(self.state)

        @property
        def row_factory(self):
            return self.connection.row_factory

        @row_factory.setter
        def row_factory(self, value):
            self.connection.row_factory = value

        def execute(self, *args, **kwargs):
            return self.connection.execute(*args, **kwargs)

        def commit(self) -> None:
            self.connection.commit()

        def rollback(self) -> None:
            self.connection.rollback()

        def close(self) -> None:
            self.state["closed"] = True
            self.connection.close()

    monkeypatch.setattr(
        database_module.sqlite3,
        "connect",
        lambda *args, **kwargs: TrackedConnection(original_connect(*args, **kwargs)),
    )

    assert db.get_state("missing", "fallback") == "fallback"
    assert tracked == [{"closed": True}]


def test_enqueue_access_denied_marks_failed_and_returns_502(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app

    db = Database(tmp_path / "fail.db")
    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("APP_REQUIRE_AUTH", raising=False)

    class DeniedLambdaClient:
        def invoke(self, **_kwargs):
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "not authorized to invoke"}},
                "Invoke",
            )

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda _service, region_name=None: DeniedLambdaClient()),
    )

    resp = TestClient(web_app.app).post("/api/pipeline/run", json={"mode": "real"})
    assert resp.status_code == 502
    assert "AccessDeniedException" in resp.json()["detail"]
    assert db.get_state("telegram_pipeline_active") == "failed"
    status = web_app._pipeline_status()
    assert status["status"] == "error"
    assert "AccessDeniedException" in status["last_message"]


def test_healthcheck_rejects_gemini_key_with_whitespace(monkeypatch, tmp_path: Path) -> None:
    import src.agent.healthcheck as hc

    empty_state = tmp_path / "empty-state"
    empty_state.mkdir()
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(empty_state))
    monkeypatch.setenv("GEMINI_API_KEY", " AIzaSyFakeKeyWithSpaces123456 ")

    try:
        hc.run_gemini_healthcheck()
    except hc.HealthcheckError as exc:
        assert exc.etapa == 2
        assert "espaços" in str(exc)
    else:
        raise AssertionError("Expected HealthcheckError(2) for GEMINI_API_KEY with whitespace")


def test_enqueue_non_202_does_not_double_wrap_enqueue_error(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app

    db = Database(tmp_path / "non202.db")
    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("APP_REQUIRE_AUTH", raising=False)

    class Non202LambdaClient:
        def invoke(self, **_kwargs):
            return {"StatusCode": 500}

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda _service, region_name=None: Non202LambdaClient()),
    )

    resp = TestClient(web_app.app).post("/api/pipeline/run", json={"mode": "real"})
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "HTTP 500" in detail
    assert "_PipelineEnqueueError" not in detail
    assert db.get_state("telegram_pipeline_active") == "failed"
    last_error = db.get_state("telegram_pipeline_last_error")
    assert "HTTP 500" in last_error
    assert "_PipelineEnqueueError" not in last_error


def test_legacy_active_state_without_valid_timestamp_expires_and_recovers(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app

    db = Database(tmp_path / "legacy.db")
    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")

    class AcceptedLambdaClient:
        def invoke(self, **_kwargs):
            return {"StatusCode": 202}

    monkeypatch.setitem(
        sys.modules,
        "boto3",
        types.SimpleNamespace(client=lambda _service, region_name=None: AcceptedLambdaClient()),
    )

    for legacy_state, raw_ts, next_update_id in (
        ("queued:10", "", 201),
        ("running:11", "", 202),
        ("running:12", "not-a-timestamp", 203),
    ):
        db.set_state("telegram_pipeline_active", legacy_state)
        db.set_state("telegram_pipeline_active_at", raw_ts)
        assert web_app._pipeline_status()["status"] == "error"
        recovered = web_app._enqueue_telegram_pipeline(next_update_id)
        assert recovered["status"] == "queued"
        assert recovered["update_id"] == next_update_id


def test_lambda_sync_from_s3_restores_dotenv_and_runs_all_healthchecks(monkeypatch, tmp_path: Path, caplog) -> None:
    """Reproduz o cenário do CloudWatch (sem /var/task/.env) com newpostdin/state/.env no S3."""
    import logging
    import src.agent.healthcheck as hc
    import src.pipeline as pipeline

    module = importlib.import_module("src.lambda_handler")
    state_dir = tmp_path / "tmp-newpostdin"
    monkeypatch.setattr(module, "STATE_DIR", state_dir)
    monkeypatch.setattr(module, "STATE_BUCKET", "test-state-bucket")
    monkeypatch.setenv("NEWPOSTDIN_STATE_DIR", str(state_dir))
    monkeypatch.setattr(hc, "PROJECT_ROOT", tmp_path / "var-task-no-env")

    fake_gemini = "AIzaSyFakeS3GeminiKey123456789"
    fake_tg = "123456789:AAFakeS3TelegramTokenXYZ"
    fake_chat = "987654321"
    fake_li = "AQFakeS3LinkedInToken123456789"
    for key in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "LINKEDIN_ACCESS_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    env_payload = (
        f"GEMINI_API_KEY={fake_gemini}\n"
        f"TELEGRAM_BOT_TOKEN={fake_tg}\n"
        f"TELEGRAM_CHAT_ID={fake_chat}\n"
        f"LINKEDIN_ACCESS_TOKEN={fake_li}\n"
    )

    class FakePaginator:
        def paginate(self, **_kwargs):
            return [{"Contents": [{"Key": "newpostdin/state/.env"}]}]

    class FakeS3:
        def get_paginator(self, _op: str):
            return FakePaginator()

        def download_file(self, bucket: str, key: str, dest: str) -> None:
            assert bucket == "test-state-bucket"
            assert key == "newpostdin/state/.env"
            Path(dest).write_text(env_payload, encoding="utf-8")

    monkeypatch.setattr(module, "_s3_client", lambda: FakeS3())
    monkeypatch.setattr(module, "_sync_to_s3", lambda: None)
    monkeypatch.setattr(module, "_try_acquire_state_lock", lambda *_args: 1)
    monkeypatch.setattr(module, "_assert_state_lock", lambda *_args: None)
    monkeypatch.setattr(module, "_release_state_lock", lambda *_args: None)

    monkeypatch.setattr(hc, "_test_api_connection", lambda api_key, model=None: None)
    monkeypatch.setattr(hc, "run_telegram_healthcheck", lambda env_path=None: ("fake_bot", fake_chat))
    monkeypatch.setattr(hc, "run_linkedin_healthcheck", lambda env_path=None: ("Fake Owner", "sub-1"))
    monkeypatch.setattr(pipeline, "step_1_ingest", lambda _db: 0)

    class EmptyDb:
        def __init__(self) -> None:
            self._state: dict[str, str] = {}

        def get_state(self, key: str, default: str = "") -> str:
            return self._state.get(key, default)

        def set_state(self, key: str, value: str) -> None:
            self._state[key] = value

        def get_next_pending_article(self):
            return None

    fake_db = EmptyDb()
    monkeypatch.setattr(module, "Database", lambda: fake_db)
    monkeypatch.setattr(pipeline, "Database", lambda: fake_db)
    monkeypatch.setattr(module, "run_pipeline", pipeline.run_pipeline)

    with caplog.at_level(logging.INFO, logger=module._logger.name):
        result = module.handler({"newpostdin_worker": "run_pipeline", "update_id": 99}, None)

    assert result == {"ok": True, "completed": True}
    assert (state_dir / ".env").is_file()
    assert fake_db.get_state("telegram_pipeline_active") == "completed"
    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "env_file=present" in combined_logs
    assert "synced_keys=4" in combined_logs
    for secret in (fake_gemini, fake_tg, fake_li):
        assert secret not in combined_logs


def test_lambda_sync_from_s3_warns_when_dotenv_missing_in_bucket(monkeypatch, tmp_path: Path, caplog) -> None:
    import logging

    module = importlib.import_module("src.lambda_handler")
    monkeypatch.setattr(module, "STATE_DIR", tmp_path / "empty-state")
    monkeypatch.setattr(module, "STATE_BUCKET", "test-state-bucket")

    class EmptyPaginator:
        def paginate(self, **_kwargs):
            return [{"Contents": []}]

    class EmptyS3:
        def get_paginator(self, _op: str):
            return EmptyPaginator()

    monkeypatch.setattr(module, "_s3_client", lambda: EmptyS3())

    with caplog.at_level(logging.WARNING, logger=module._logger.name):
        module._sync_from_s3()

    combined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "newpostdin/state/.env" in combined
    assert "test-state-bucket" in combined
