"""Testes de regressão para o comando /solicitar_news no Telegram (#5)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

from fastapi.testclient import TestClient


def test_webhook_update_autoriza_chat_bloqueia_edited_e_valida_grupo(monkeypatch, tmp_path: Path) -> None:
    import src.review.telegram_bot as tg_mod

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:AAFakeTokenForIssue5Test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.delenv("TELEGRAM_OWNER_USER_ID", raising=False)

    # Chat privado autorizado
    ok = tg_mod.process_telegram_webhook_update(
        {"update_id": 1, "message": {"text": "/solicitar_news@NewPostDinBot", "chat": {"id": 42, "type": "private"}}},
        output_dir=tmp_path,
    )
    assert ok == {"ok": True, "type": "request_news"}

    # Chat não autorizado
    other = tg_mod.process_telegram_webhook_update(
        {"update_id": 2, "message": {"text": "/solicitar_news", "chat": {"id": 999, "type": "private"}}},
        output_dir=tmp_path,
    )
    assert other == {"ok": True, "type": "ignored"}

    # edited_message deve ser ignorado
    edited = tg_mod.process_telegram_webhook_update(
        {"update_id": 3, "edited_message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        output_dir=tmp_path,
    )
    assert edited == {"ok": True, "type": "ignored"}

    # Grupo exige TELEGRAM_OWNER_USER_ID igual a from.id
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100123")
    group_no_owner = tg_mod.process_telegram_webhook_update(
        {"update_id": 4, "message": {"text": "/solicitar_news", "chat": {"id": -100123, "type": "supergroup"}, "from": {"id": 77}}},
        output_dir=tmp_path,
    )
    assert group_no_owner == {"ok": True, "type": "ignored"}

    monkeypatch.setenv("TELEGRAM_OWNER_USER_ID", "77")
    group_other_user = tg_mod.process_telegram_webhook_update(
        {"update_id": 5, "message": {"text": "/solicitar_news", "chat": {"id": -100123, "type": "supergroup"}, "from": {"id": 88}}},
        output_dir=tmp_path,
    )
    assert group_other_user == {"ok": True, "type": "ignored"}

    group_owner = tg_mod.process_telegram_webhook_update(
        {"update_id": 6, "message": {"text": "/solicitar_news", "chat": {"id": -100123, "type": "supergroup"}, "from": {"id": 77}}},
        output_dir=tmp_path,
    )
    assert group_owner == {"ok": True, "type": "request_news"}


def test_configure_telegram_webhook_registra_comando_solicitar_news(monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:AAFakeTokenForIssue5Test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    calls: list[tuple[str, dict]] = []

    def fake_tg_call(_client, _token, method, payload, timeout_s=15.0):
        calls.append((method, payload))
        return {"ok": True}

    monkeypatch.setattr(tg_mod, "_tg_call", fake_tg_call)
    res = tg_mod.configure_telegram_webhook("https://example.execute-api.us-east-1.amazonaws.com/telegram/webhook", "a" * 32)
    assert res == {"ok": True}
    assert [m for m, _ in calls] == ["setWebhook", "setMyCommands"]
    assert calls[1][1]["commands"][0]["command"] == "solicitar_news"
    assert calls[1][1]["scope"] == {"type": "chat", "chat_id": "42"}


def test_panel_and_telegram_call_the_same_real_mode_enqueue_service(monkeypatch) -> None:
    import src.web.app as web_app

    monkeypatch.setenv("APP_REQUIRE_AUTH", "0")
    monkeypatch.setenv("TELEGRAM_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "webhook-secret-for-shared-service-test")
    update_ids: list[int] = []
    receipts: list[str] = []

    def fake_enqueue(update_id: int) -> dict:
        update_ids.append(update_id)
        return {"running": True, "status": "queued", "last_message": "queued"}

    monkeypatch.setattr(web_app, "_enqueue_telegram_pipeline", fake_enqueue)
    monkeypatch.setattr(
        web_app,
        "process_telegram_webhook_update",
        lambda _update, _output_dir: {"ok": True, "type": "request_news"},
    )
    monkeypatch.setattr(web_app, "send_telegram_message", receipts.append)

    with TestClient(web_app.app) as client:
        panel = client.post("/api/pipeline/run", json={"mode": "real"})
        telegram = client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret-for-shared-service-test"},
            json={"update_id": 801, "message": {}},
        )

    assert panel.status_code == 200
    assert panel.json()["pipeline"]["status"] == "queued"
    assert telegram.status_code == 200
    assert telegram.json()["pipeline"]["status"] == "queued"
    assert len(update_ids) == 2
    assert update_ids[1] == 801
    assert "enfileirado" in receipts[0].lower()


def test_webhook_recibos_enfileirado_duplicado_ocupado_e_falha(monkeypatch, tmp_path: Path) -> None:
    import src.web.app as web_app
    from src.db.database import Database
    from src.db.job_store import JobStore

    db_path = tmp_path / "webhook_receipts.db"
    db = Database(db_path)
    store = JobStore(db_path)

    secret_tg_token = "123456789:AAFakeSecretTelegramTokenXYZ"
    monkeypatch.setenv("TELEGRAM_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "webhook-secret-for-issue5-tests")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", secret_tg_token)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "newpostdin-v2-app")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setattr(web_app, "Database", lambda: db)
    monkeypatch.setattr(web_app, "JobStore", lambda *_args, **_kwargs: store)

    receipts: list[str] = []
    monkeypatch.setattr(web_app, "send_telegram_message", lambda text: receipts.append(text))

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

    headers = {"X-Telegram-Bot-Api-Secret-Token": "webhook-secret-for-issue5-tests"}
    with TestClient(web_app.app) as client:
        # 1) Segredo inválido -> 403
        bad_secret = client.post(
            "/telegram/webhook",
            json={"update_id": 10, "message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        )
        assert bad_secret.status_code == 403

        # 2) Enfileirado
        r_queued = client.post(
            "/telegram/webhook",
            headers=headers,
            json={"update_id": 11, "message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        )
        assert r_queued.status_code == 200
        assert r_queued.json()["pipeline"]["status"] == "queued"
        assert len(invocations) == 1
        assert invocations[0]["InvocationType"] == "Event"
        assert json.loads(invocations[0]["Payload"]) == {"newpostdin_worker": "run_pipeline", "update_id": 11}
        assert "enfileirado" in receipts[-1].lower()

        # 3) Duplicado (mesmo update_id)
        r_dup = client.post(
            "/telegram/webhook",
            headers=headers,
            json={"update_id": 11, "message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["pipeline"]["duplicate"] is True
        assert len(invocations) == 1
        assert "já foi registrada" in receipts[-1].lower()

        # 4) Ocupado (outro update_id enquanto 11 está ativo)
        r_busy = client.post(
            "/telegram/webhook",
            headers=headers,
            json={"update_id": 12, "message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        )
        assert r_busy.status_code == 200
        assert r_busy.json()["pipeline"]["status"] == "busy"
        assert len(invocations) == 1
        assert "em andamento" in receipts[-1].lower()

        # 5) Falha ao enfileirar -> recibo curto sem vazar segredo
        db.set_state("telegram_pipeline_active", "")

        class FailingLambdaClient:
            def invoke(self, **_kwargs):
                raise RuntimeError(f"Invoke error with https://api.telegram.org/bot{secret_tg_token}/sendMessage")

        monkeypatch.setitem(
            sys.modules,
            "boto3",
            types.SimpleNamespace(client=lambda _service, region_name=None: FailingLambdaClient()),
        )
        r_fail = client.post(
            "/telegram/webhook",
            headers=headers,
            json={"update_id": 13, "message": {"text": "/solicitar_news", "chat": {"id": 42, "type": "private"}}},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["pipeline"] == {"running": False, "status": "failed"}
        assert "não consegui iniciar" in receipts[-1].lower()
        assert secret_tg_token not in receipts[-1]
