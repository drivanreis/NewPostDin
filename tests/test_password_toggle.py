from __future__ import annotations

from fastapi.testclient import TestClient

import src.web.app as web_app


def test_password_toggles_render_on_all_auth_routes(monkeypatch) -> None:
    monkeypatch.setattr(web_app, "_auth_owner", lambda: None)
    monkeypatch.setattr(web_app, "_valid_challenge_cookie", lambda *_args: "test-nonce")

    class PendingChallenge:
        @staticmethod
        def get_state(_key: str) -> str:
            return "pending"

    monkeypatch.setattr(web_app, "_auth_database", PendingChallenge)
    client = TestClient(web_app.app, follow_redirects=False)

    pages = {
        "/login": ["password"],
        "/register": ["password", "password-confirm"],
        "/password/recover/verify": ["password", "password-confirm"],
    }
    for route, field_ids in pages.items():
        response = client.get(route)
        assert response.status_code == 200
        html = response.text
        assert '/static/password-toggle.css' in html
        assert '/static/password-toggle.js' in html
        for field_id in field_ids:
            field = f'id="{field_id}"'
            field_pos = html.index(field)
            input_start = html.rfind("<input", 0, field_pos)
            input_end = html.index(">", field_pos) + 1
            field_markup = html[input_start:input_end]
            assert 'type="password"' in field_markup
            next_input = html.find("<input", input_end)
            control_end = html.find("</span>", input_end)
            assert control_end >= input_end
            assert next_input == -1 or control_end < next_input
            toggle = html[input_end:control_end]
            assert 'type="button"' in toggle
            assert 'aria-label="Mostrar senha"' in toggle
            assert 'aria-pressed="false"' in toggle


def test_static_panel_loads_generic_password_toggle_assets() -> None:
    from pathlib import Path

    html = (Path(web_app.__file__).parent / "static" / "index.html").read_text()
    assert '/static/password-toggle.css' in html
    assert '/static/password-toggle.js' in html
