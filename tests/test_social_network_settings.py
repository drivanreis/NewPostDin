from __future__ import annotations

import ipaddress
import json
from pathlib import Path
import socket

import pytest
from fastapi.testclient import TestClient

from src.db.database import Database


def _guard_local_connection(sock, address, real_connect):
    unix_family = getattr(socket, "AF_UNIX", None)
    if unix_family is not None and sock.family == unix_family:
        return real_connect(sock, address)
    host = address[0] if isinstance(address, tuple) else ""
    try:
        is_loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise AssertionError(f"external connection blocked by test guard: {host}")
    return real_connect(sock, address)


def test_outbound_guard_rejects_external_connection_before_socket_call() -> None:
    class FakeSocket:
        family = socket.AF_INET

    calls = []

    def real_connect(_sock, _address):
        calls.append("connected")

    with pytest.raises(AssertionError, match="external connection blocked"):
        _guard_local_connection(FakeSocket(), ("203.0.113.9", 443), real_connect)
    assert calls == []


def test_social_pause_state_persists_and_rejects_unknown_network(tmp_path: Path) -> None:
    from src.web.services import get_social_network_states, set_social_network_paused

    db = Database(tmp_path / "social.db")
    assert get_social_network_states(db)["linkedin"]["paused"] is False
    assert set_social_network_paused("linkedin", True, db) == {"paused": True}
    assert get_social_network_states(db)["linkedin"]["paused"] is True
    assert set_social_network_paused("linkedin", False, db) == {"paused": False}
    assert get_social_network_states(db)["linkedin"]["paused"] is False

    try:
        set_social_network_paused("unknown", True, db)
    except ValueError as exc:
        assert "inválida" in str(exc)
    else:
        raise AssertionError("Unknown network must be rejected")


def test_social_pause_api_returns_only_flags(tmp_path: Path, monkeypatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    monkeypatch.setattr(
        socket.socket,
        "connect",
        lambda sock, address: _guard_local_connection(sock, address, real_connect),
    )
    monkeypatch.setattr(
        socket.socket,
        "connect_ex",
        lambda sock, address: _guard_local_connection(sock, address, real_connect_ex),
    )
    import src.web.services as services
    from src.web.app import app

    db = Database(tmp_path / "api-social.db")
    monkeypatch.setattr(services, "Database", lambda: db)
    client = TestClient(app)

    get_response = client.get("/api/social-networks")
    assert get_response.status_code == 200
    assert get_response.json()["linkedin"] == {"paused": False}
    post_response = client.post("/api/social-networks/linkedin/pause", json={"paused": True})
    assert post_response.status_code == 200
    assert post_response.json() == {"paused": True}
    assert set(post_response.json()) == {"paused"}


@pytest.mark.parametrize("network", ["linkedin", "bluesky", "x"])
def test_paused_network_callback_does_not_publish_or_remove_draft(
    network: str, tmp_path: Path, monkeypatch
) -> None:
    import src.review.telegram_bot as telegram
    from src.web.services import set_social_network_paused

    db = Database(tmp_path / "callback-social.db")
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    markdown = output_dir / f"20261230-paused-{network}.md"
    markdown.write_text("# Paused\n\n---\n\nRascunho de teste.", encoding="utf-8")
    db.upsert_article(f"https://example.test/paused-{network}", "Paused", source="Test")
    article = db.get_next_pending_article()
    assert article is not None
    post_id = db.save_post(
        article["id"], "Paused", "Hook", "Rascunho de teste.", "awaiting_telegram", True, str(markdown)
    )
    db.mark_article_status(article["id"], "processed")
    set_social_network_paused(network, True, db)
    monkeypatch.setattr(
        telegram,
        "_publish_to_channel",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not publish")),
    )
    callbacks: list[dict] = []
    monkeypatch.setattr(
        telegram,
        "_tg_call",
        lambda client, token, method, payload, timeout_s=15.0: callbacks.append(payload)
        or {"ok": True, "result": {}},
    )

    action = "approve" if network == "linkedin" else f"approve_{network}"
    telegram._handle_callback(
        None,
        "fake-token",
        "owner-chat",
        {
            "id": "pause-callback",
            "data": f"{action}:{telegram.short_file_id(markdown.name)}",
            "message": {"message_id": 11, "chat": {"id": "owner-chat"}},
        },
        output_dir,
        db,
        {markdown.name},
    )

    post = db.get_post(post_id)
    assert post is not None
    assert post["status"] == "awaiting_telegram"
    assert json.loads(post["publication_status_json"])[network]["status"] == "paused"
    assert markdown.is_file()
    assert any("pausado" in item.get("text", "").lower() for item in callbacks)


def test_paused_linkedin_blocks_deferred_publication(tmp_path: Path, monkeypatch) -> None:
    from src.web.services import set_social_network_paused
    import src.web.services as services

    db = Database(tmp_path / "deferred-pause.db")
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    markdown = output_dir / "20261230-deferred.md"
    markdown.write_text("# Deferred\n\n---\n\nGancho técnico suficientemente claro.\n\nCorpo técnico com contexto e validação, contendo mais de quarenta caracteres.", encoding="utf-8")
    db.upsert_article("https://example.test/deferred-pause", "Deferred", source="Test")
    article = db.get_next_pending_article()
    assert article is not None
    post_id = db.save_post(
        article["id"], "Deferred", "Gancho técnico suficientemente claro.",
        "Corpo técnico com contexto e validação, contendo mais de quarenta caracteres.",
        "deferred", True, str(markdown),
    )
    set_social_network_paused("linkedin", True, db)
    monkeypatch.setattr(services, "publish_post", lambda body: (_ for _ in ()).throw(AssertionError("must not publish")))

    try:
        services.publish_deferred_item(post_id, db=db, output_dir=output_dir)
    except ValueError as exc:
        assert "pausado" in str(exc)
    else:
        raise AssertionError("Paused LinkedIn must block deferred publishing")
    assert markdown.is_file()
    assert db.get_post(post_id)["status"] == "deferred"


def test_social_tab_separates_credentials_and_connection_tests() -> None:
    html = (Path(__file__).resolve().parents[1] / "src/web/static/index.html").read_text(encoding="utf-8")
    assert 'data-tab="redes"' in html
    assert 'id="social-env-fields-container"' in html
    assert 'id="btn-test-linkedin"' in html
    keys_section = html.split('id="tab-chaves"', 1)[1].split('id="tab-redes"', 1)[0]
    assert 'id="btn-test-linkedin"' not in keys_section
