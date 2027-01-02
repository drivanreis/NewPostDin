from __future__ import annotations

import json

from fastapi.testclient import TestClient

import src.web.app as web_app


class MemoryAuthDatabase:
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self.state = dict(initial or {})

    def get_state(self, key: str) -> str:
        return self.state.get(key, "")

    def set_state(self, key: str, value: str) -> None:
        self.state[key] = value


def _owner(password: str = "StrongPass1!") -> dict[str, str]:
    salt = "ab" * 16
    return {
        "email": "owner@example.test",
        "phone": "+15555550123",
        "salt": salt,
        "password_hash": web_app._password_hash(password, salt),
        "password_changed_at": "0",
    }


def _client() -> TestClient:
    return TestClient(web_app.app, base_url="https://testserver", follow_redirects=False)


def test_first_owner_registration_creates_session_without_otp(monkeypatch) -> None:
    monkeypatch.setenv("APP_REQUIRE_AUTH", "1")
    monkeypatch.setenv("APP_REQUIRE_MFA", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    db = MemoryAuthDatabase()
    monkeypatch.setattr(web_app, "_auth_database", lambda: db)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(web_app, "_send_auth_code", lambda code, purpose: calls.append((code, purpose)))

    client = _client()
    login_page = client.get("/login")
    assert "verificação em duas etapas está desativada" in login_page.text
    bootstrap = client.post("/login", data={"username": "Admin", "password": "Admin"})
    assert bootstrap.status_code == 303
    assert bootstrap.headers["location"] == "/register"
    assert client.get("/register").status_code == 200

    response = client.post(
        "/register",
        data={
            "email": "new-owner@example.test",
            "phone": "+15555550123",
            "password": "StrongPass1!",
            "password_confirm": "StrongPass1!",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert web_app._SESSION_COOKIE in response.cookies
    assert calls == []
    owner = json.loads(db.get_state(web_app._AUTH_OWNER_KEY))
    assert owner["email"] == "new-owner@example.test"
    assert owner["phone"] == "+15555550123"
    assert db.get_state(web_app._AUTH_PENDING_ENROLLMENT_KEY) == ""


def test_login_without_mfa_opens_session_without_telegram(monkeypatch) -> None:
    monkeypatch.setenv("APP_REQUIRE_AUTH", "1")
    monkeypatch.setenv("APP_REQUIRE_MFA", "0")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    db = MemoryAuthDatabase({web_app._AUTH_OWNER_KEY: json.dumps(_owner())})
    monkeypatch.setattr(web_app, "_auth_database", lambda: db)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(web_app, "_send_auth_code", lambda code, purpose: calls.append((code, purpose)))

    response = _client().post(
        "/login", data={"username": "owner@example.test", "password": "StrongPass1!"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert web_app._SESSION_COOKIE in response.cookies
    assert calls == []


def test_login_with_mfa_sends_code_and_explains_telegram_destination(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APP_REQUIRE_MFA", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-private-chat")
    monkeypatch.setattr(web_app, "ENV_PATH", tmp_path / ".env")
    db = MemoryAuthDatabase({web_app._AUTH_OWNER_KEY: json.dumps(_owner())})
    monkeypatch.setattr(web_app, "_auth_database", lambda: db)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(web_app, "_send_auth_code", lambda code, purpose: calls.append((code, purpose)))

    client = _client()
    assert "chat privado do bot Telegram configurado para esta instalação" in client.get("/login").text
    response = client.post(
        "/login", data={"username": "owner@example.test", "password": "StrongPass1!"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login/verify"
    assert len(calls) == 1
    assert calls[0][1] == "entrar"
    verify_page = client.get("/login/verify")
    assert verify_page.status_code == 200
    assert "chat privado do bot Telegram configurado para esta instalação" in verify_page.text
    assert "fake-private-chat" not in verify_page.text


def test_mfa_without_phone_or_telegram_configuration_shows_actionable_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APP_REQUIRE_MFA", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setattr(web_app, "ENV_PATH", tmp_path / "missing.env")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(web_app, "_send_auth_code", lambda code, purpose: calls.append((code, purpose)))

    for owner, expected in [
        (_owner() | {"phone": ""}, "não tem telefone cadastrado"),
        (_owner(), "TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID"),
    ]:
        db = MemoryAuthDatabase({web_app._AUTH_OWNER_KEY: json.dumps(owner)})
        monkeypatch.setattr(web_app, "_auth_database", lambda db=db: db)
        response = _client().post(
            "/login", data={"username": "owner@example.test", "password": "StrongPass1!"}
        )
        assert response.status_code == 503
        assert expected in response.text
        assert web_app._SESSION_COOKIE not in response.cookies
    assert calls == []


def test_mfa_send_failure_returns_actionable_error_without_challenge_loop(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("APP_REQUIRE_MFA", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-bot-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "fake-private-chat")
    monkeypatch.setattr(web_app, "ENV_PATH", tmp_path / ".env")
    db = MemoryAuthDatabase({web_app._AUTH_OWNER_KEY: json.dumps(_owner())})
    monkeypatch.setattr(web_app, "_auth_database", lambda: db)
    calls: list[tuple[str, str]] = []

    def fail_send(code: str, purpose: str) -> None:
        calls.append((code, purpose))
        raise RuntimeError("simulated unavailable Telegram")

    monkeypatch.setattr(web_app, "_send_auth_code", fail_send)
    response = _client().post(
        "/login", data={"username": "owner@example.test", "password": "StrongPass1!"}
    )
    assert response.status_code == 503
    assert "não foi possível acessar o chat privado do bot Telegram configurado para esta instalação" in response.text
    assert "/login/verify" not in response.text
    assert len(calls) == 1


def test_auth_password_requirement_is_independent_from_mfa(monkeypatch) -> None:
    monkeypatch.setenv("APP_REQUIRE_AUTH", "1")
    monkeypatch.delenv("APP_REQUIRE_MFA", raising=False)
    assert web_app._admin_auth_required() is True
    assert web_app._admin_mfa_required() is False
