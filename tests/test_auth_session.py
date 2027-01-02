from __future__ import annotations

from http.cookies import SimpleCookie

from starlette.requests import Request
from starlette.responses import Response

import src.web.app as web_app


def test_session_cookie_round_trip(monkeypatch) -> None:
    email = "owner@example.test"
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")
    monkeypatch.setattr(
        web_app,
        "_auth_owner",
        lambda: {"email": email, "phone": "+15555550123", "password_changed_at": "0"},
    )

    response = Response()
    web_app._set_session_cookie(response, email)
    cookie = SimpleCookie(response.headers["set-cookie"])[web_app._SESSION_COOKIE].value
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "path": "/",
            "query_string": b"",
            "headers": [(b"cookie", f"{web_app._SESSION_COOKIE}={cookie}".encode())],
        }
    )

    assert web_app._valid_admin_session(request)


def test_send_auth_code_uses_telegram_helper(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        web_app,
        "send_telegram_auth_code",
        lambda code, purpose: calls.append((code, purpose)),
    )

    web_app._send_auth_code("A1B2C3", "entrar")

    assert calls == [("A1B2C3", "entrar")]
