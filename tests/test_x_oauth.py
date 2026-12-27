from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from src.web import app as web_app
from src.web import services


SESSION_SECRET = "x-oauth-test-session-secret-at-least-32-chars"


def _write_env(path: Path, **values: str) -> None:
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")


def test_x_pkce_authorization_url_and_encrypted_state(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    _write_env(env_path, X_CLIENT_ID="client-id", X_REDIRECT_URI="https://example.test/api/x/oauth/callback")

    url, encrypted = services.create_x_oauth_authorization(
        "https://example.test/api/x/oauth/callback", SESSION_SECRET, env_path
    )
    query = parse_qs(urlparse(url).query)
    payload = services._fernet_for_session_secret(SESSION_SECRET).decrypt(encrypted.encode())
    import json

    state = json.loads(payload)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(state["verifier"].encode()).digest()).rstrip(b"=").decode()

    assert url.startswith("https://x.com/i/oauth2/authorize?")
    assert query["client_id"] == ["client-id"]
    assert query["redirect_uri"] == ["https://example.test/api/x/oauth/callback"]
    assert query["code_challenge"] == [challenge]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [state["state"]]
    assert "offline.access" in query["scope"][0]
    assert state["verifier"] not in encrypted


def test_x_oauth_rejects_wrong_state_before_token_exchange(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = tmp_path / ".env"
    _write_env(env_path, X_CLIENT_ID="client-id", X_REDIRECT_URI="https://example.test/api/x/oauth/callback")
    _, cookie = services.create_x_oauth_authorization(
        "https://example.test/api/x/oauth/callback", SESSION_SECRET, env_path
    )
    monkeypatch.setattr(services.httpx, "post", lambda *args, **kwargs: pytest.fail("unexpected token exchange"))

    with pytest.raises(ValueError, match="State OAuth inválido"):
        services.complete_x_oauth_authorization(
            "authorization-code", "wrong-state", cookie,
            "https://example.test/api/x/oauth/callback", SESSION_SECRET, env_path,
        )


def test_x_oauth_callback_stores_tokens_privately(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_path = tmp_path / ".env"
    _write_env(env_path, X_CLIENT_ID="client-id", X_REDIRECT_URI="https://example.test/api/x/oauth/callback")
    _, cookie = services.create_x_oauth_authorization(
        "https://example.test/api/x/oauth/callback", SESSION_SECRET, env_path
    )
    payload = services._fernet_for_session_secret(SESSION_SECRET).decrypt(cookie.encode()).decode()
    import json

    state = json.loads(payload)["state"]
    calls = []
    monkeypatch.setattr(
        services.httpx,
        "post",
        lambda url, **kwargs: calls.append((url, kwargs)) or SimpleNamespace(
            status_code=200,
            json=lambda: {"access_token": "access-private", "refresh_token": "refresh-private", "expires_in": 3600},
        ),
    )

    services.complete_x_oauth_authorization(
        "authorization-code", state, cookie,
        "https://example.test/api/x/oauth/callback", SESSION_SECRET, env_path,
    )
    raw = services.read_env_raw(env_path)
    overview = services.get_env_overview(env_path)

    assert calls[0][0] == "https://api.x.com/2/oauth2/token"
    assert calls[0][1]["data"]["code_verifier"]
    assert raw["X_OAUTH_ACCESS_TOKEN"] == "access-private"
    assert raw["X_OAUTH_REFRESH_TOKEN"] == "refresh-private"
    assert "access-private" not in str(overview)
    assert "refresh-private" not in str(overview)


def test_x_connection_refreshes_expired_token_and_uses_bearer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / ".env"
    _write_env(
        env_path,
        X_CLIENT_ID="client-id",
        X_OAUTH_ACCESS_TOKEN="expired-access",
        X_OAUTH_REFRESH_TOKEN="refresh-private",
        X_OAUTH_TOKEN_EXPIRES_AT="1",
    )
    post_calls = []
    get_calls = []
    monkeypatch.setattr(
        services.httpx,
        "post",
        lambda url, **kwargs: post_calls.append((url, kwargs)) or SimpleNamespace(
            status_code=200,
            json=lambda: {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600},
        ),
    )
    monkeypatch.setattr(
        services.httpx,
        "get",
        lambda url, **kwargs: get_calls.append((url, kwargs)) or SimpleNamespace(
            status_code=200, json=lambda: {"data": {"id": "42", "username": "newpostdin"}}
        ),
    )

    result = services.test_x_connection(env_path)

    assert result.ok is True
    assert post_calls[0][1]["data"]["grant_type"] == "refresh_token"
    assert get_calls[0][1]["headers"]["Authorization"] == "Bearer new-access"
    assert services.read_env_raw(env_path)["X_OAUTH_REFRESH_TOKEN"] == "new-refresh"


def test_x_oauth_start_sets_http_only_lax_cookie_and_validates_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_REQUIRE_AUTH", raising=False)
    monkeypatch.setenv("APP_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("X_CLIENT_ID", "client-id")
    monkeypatch.delenv("X_REDIRECT_URI", raising=False)
    monkeypatch.setattr(
        web_app,
        "read_env_raw",
        lambda: {"X_REDIRECT_URI": "http://testserver/api/x/oauth/callback"},
    )

    with TestClient(web_app.app, follow_redirects=False) as client:
        response = client.get("/api/x/oauth/start")

    assert response.status_code == 303
    assert "code_challenge_method=S256" in response.headers["location"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "samesite=lax" in response.headers["set-cookie"].lower()
    assert response.headers["cache-control"] == "no-store"
    assert "code_verifier" not in response.headers["location"]


def test_x_oauth_start_requires_admin_but_callback_requires_valid_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_REQUIRE_AUTH", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("X_CLIENT_ID", "client-id")
    monkeypatch.setenv("X_REDIRECT_URI", "http://testserver/api/x/oauth/callback")
    monkeypatch.setattr(
        services.httpx,
        "post",
        lambda *args, **kwargs: pytest.fail("callback without OAuth state must not exchange a code"),
    )

    client = TestClient(web_app.app, follow_redirects=False)
    assert client.get("/api/x/oauth/start").status_code == 401
    callback = client.get(
        "/api/x/oauth/callback?code=authorization-code&state=attacker-state"
    )
    assert callback.status_code == 303
    assert "x_oauth=error" in callback.headers["location"]
