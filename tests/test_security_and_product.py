"""Testes automatizados de seguranca, painel web, instaladores e pipeline NewPostDin."""

from __future__ import annotations

import os
import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from src.agent.healthcheck import SecretMaskingFilter
from src.ingest.filters import evaluate_article_filter
from src.ingest.rss_fetcher import ExtractedArticle, is_blocked_host
from src.pipeline import is_article_relevant, step_3_generate, step_4_validate
from src.web.app import HOST, PORT, app
from src.web.services import read_env_raw, sanitize_log_message

ROOT_DIR = Path(__file__).resolve().parents[1]
client = TestClient(app)


def test_bind_estrito_loopback() -> None:
    assert HOST == "127.0.0.1"
    assert PORT == 8000


def test_headers_seguranca_e_rotas_principais() -> None:
    for path in ("/", "/static/styles.css", "/static/app.js", "/static/logo.jpg", "/api/health", "/api/dashboard"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"
        assert resp.headers.get("referrer-policy") == "no-referrer"
        assert "script-src 'self'" in resp.headers.get("content-security-policy", "")
    logo_resp = client.get("/static/logo.jpg")
    assert logo_resp.headers.get("content-type", "").startswith("image/jpeg")
    assert len(logo_resp.content) > 0


def test_telegram_webhook_auth_mode_and_request_news(monkeypatch) -> None:
    import src.web.app as web_app

    monkeypatch.setenv("TELEGRAM_MODE", "webhook")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "webhook-secret-for-test")
    monkeypatch.setattr(
        web_app,
        "process_telegram_webhook_update",
        lambda update, output_dir: {"ok": True, "type": "request_news"},
    )
    monkeypatch.setattr(
        web_app.pipeline_manager,
        "start_real",
        lambda: {"running": True, "status": "running"},
    )

    update = {"update_id": 123, "message": {"text": "/solicitar_news", "chat": {"id": 42}}}
    with TestClient(web_app.app) as webhook_client:
        denied = webhook_client.post("/telegram/webhook", json=update)
        assert denied.status_code == 403

        invalid_update = webhook_client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret-for-test"},
            json={"message": {}},
        )
        assert invalid_update.status_code == 400

        accepted = webhook_client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret-for-test"},
            json=update,
        )
        assert accepted.status_code == 200
        assert accepted.json()["type"] == "request_news"
        assert accepted.json()["pipeline"]["running"] is True


def test_bootstrap_login_nao_autentica_no_painel(monkeypatch) -> None:
    monkeypatch.setenv("APP_REQUIRE_AUTH", "1")
    monkeypatch.setenv("APP_SESSION_SECRET", "session-secret-for-tests-at-least-32-chars")

    with TestClient(app, follow_redirects=False) as auth_client:
        assert auth_client.get("/").status_code == 303
        assert auth_client.get("/login").status_code == 200
        assert auth_client.get("/api/health").status_code == 401

        bad_login = auth_client.post("/login", data={"username": "owner", "password": "wrong"})
        assert bad_login.status_code == 401

        bootstrap = auth_client.post(
            "/login", data={"username": "Admin", "password": "Admin"}
        )
        assert bootstrap.status_code == 303
        assert bootstrap.headers["location"] == "/register"
        assert "newpostdin_bootstrap" in bootstrap.cookies
        assert "newpostdin_session" not in bootstrap.cookies
        assert auth_client.get("/api/health").status_code == 401


def test_telegram_set_webhook_uses_configured_public_url(monkeypatch) -> None:
    import src.web.app as web_app

    monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", "https://api.example.test/telegram/webhook")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "x" * 40)
    calls = []
    monkeypatch.setattr(
        web_app,
        "configure_telegram_webhook",
        lambda url, secret: calls.append((url, secret)) or {"ok": True},
    )

    response = TestClient(web_app.app).post("/api/telegram/webhook/configure", json={})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert calls == [("https://api.example.test/telegram/webhook", "x" * 40)]


def test_api_gateway_host_and_origin_are_allowed_only_for_us_east_1(monkeypatch) -> None:
    monkeypatch.delenv("APP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("APP_ALLOWED_ORIGINS", raising=False)
    gateway_host = "abc123.execute-api.us-east-1.amazonaws.com"

    allowed = client.get("/api/health", headers={"Host": gateway_host})
    disallowed_region = client.get(
        "/api/health", headers={"Host": "abc123.execute-api.us-west-2.amazonaws.com"}
    )
    allowed_origin = client.post(
        "/api/logs/clear",
        headers={"Host": gateway_host, "Origin": f"https://{gateway_host}"},
    )
    disallowed_origin = client.post(
        "/api/logs/clear",
        headers={"Host": gateway_host, "Origin": "https://attacker.execute-api.us-east-1.amazonaws.com"},
    )

    assert allowed.status_code == 200
    assert disallowed_region.status_code == 403
    assert allowed_origin.status_code != 403
    assert disallowed_origin.status_code == 403


def test_telegram_webhook_url_is_derived_from_validated_api_gateway_host(monkeypatch) -> None:
    import src.web.app as web_app

    monkeypatch.delenv("TELEGRAM_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "x" * 40)
    calls = []
    monkeypatch.setattr(
        web_app,
        "configure_telegram_webhook",
        lambda url, secret: calls.append((url, secret)) or {"ok": True},
    )
    host = "abc123.execute-api.us-east-1.amazonaws.com"

    response = TestClient(web_app.app).post(
        "/api/telegram/webhook/configure", json={}, headers={"Host": host}
    )

    assert response.status_code == 200
    assert calls == [(f"https://{host}/telegram/webhook", "x" * 40)]


def test_bloqueio_dns_rebinding_e_csrf_cross_origin() -> None:
    bad_host = client.get("/api/health", headers={"Host": "evil.example:8000"})
    assert bad_host.status_code == 403

    bad_origin = client.post(
        "/api/logs/clear",
        headers={"Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403

    bad_fetch_site = client.post(
        "/api/logs/clear",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert bad_fetch_site.status_code == 403

    bad_referer = client.post(
        "/api/logs/clear",
        headers={"Referer": "https://evil.example/attack.html"},
    )
    assert bad_referer.status_code == 403

    bad_ctype = client.post(
        "/api/pipeline/run",
        content=b'{"dry_run": true}',
        headers={"Content-Type": "text/plain"},
    )
    assert bad_ctype.status_code == 415


def test_env_mascarado_e_logs_sanitizados() -> None:
    resp = client.get("/api/env")
    assert resp.status_code == 200
    body = resp.text
    raw_env = read_env_raw()
    for key in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "LINKEDIN_ACCESS_TOKEN"):
        val = (raw_env.get(key) or "").strip()
        if len(val) > 10:
            assert val not in body
            sanitized = sanitize_log_message(f"URL https://api.telegram.org/bot{val}/getMe Bearer {val}")
            assert val not in sanitized


def test_validacao_tokens_telegram_e_linkedin() -> None:
    tg = client.post("/api/test/telegram", json={"bot_token": "@evil.com/steal#", "chat_id": "123"})
    assert tg.status_code == 200
    assert tg.json()["ok"] is False
    assert tg.json()["status_code"] == 400

    disc = client.post("/api/telegram/discover-chat", json={"bot_token": "../../etc/passwd"})
    assert disc.status_code == 200
    assert disc.json()["ok"] is False
    assert disc.json()["status_code"] == 400

    li = client.post("/api/test/linkedin", json={"access_token": "tok\r\nX-Evil: 1"})
    assert li.status_code == 200
    assert li.json()["ok"] is False
    assert li.json()["status_code"] == 400


def test_anti_ssrf_e_path_traversal() -> None:
    assert is_blocked_host("127.0.0.1", resolve_dns=False) is True
    assert is_blocked_host("169.254.169.254", resolve_dns=False) is True

    ssrf = client.post(
        "/api/feeds",
        json={"name": "SSRF", "url": "http://127.0.0.1/rss.xml", "category": "x", "enabled": True},
    )
    assert ssrf.status_code == 422

    trav1 = client.get("/api/output/..%2F.env")
    trav2 = client.get("/api/output/.env")
    assert trav1.status_code in (404, 422)
    assert trav2.status_code == 422


def test_env_example_sincronizado_e_gitignore_protegido() -> None:
    env_file = ROOT_DIR / ".env"
    example_file = next(
        (ROOT_DIR / name for name in (".env.example", "env.exemplo") if (ROOT_DIR / name).is_file()),
        None,
    )
    gitignore_file = ROOT_DIR / ".gitignore"

    assert example_file is not None
    assert not (ROOT_DIR / "Exemplo-env.txt").exists()

    def keys_only(path: Path) -> list[str]:
        return [
            line.split("=", 1)[0].strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        ]

    if env_file.is_file():
        assert keys_only(example_file) == keys_only(env_file)
        raw_env = read_env_raw(env_file)
        example_text = example_file.read_text(encoding="utf-8")
        for key, val in raw_env.items():
            if key != "GEMINI_MODEL" and len(val.strip()) >= 8:
                assert val.strip() not in example_text

    gi_lines = {line.strip() for line in gitignore_file.read_text(encoding="utf-8").splitlines()}
    for required in (".env", "ENV-TRUE*", "*.rar", "data/", "*.db", "output/", ".venv/"):
        assert required in gi_lines


def test_instaladores_e_lancadores_existem_com_lf_no_sh() -> None:
    for name in ("instalar.bat", "instalar.sh", "iniciar.bat", "iniciar.sh"):
        p = ROOT_DIR / name
        assert p.is_file()
    for sh_name in ("instalar.sh", "iniciar.sh"):
        raw = (ROOT_DIR / sh_name).read_bytes()
        assert b"\r\n" not in raw
        assert raw.startswith(b"#!/usr/bin/env bash\n")


def test_pipeline_dry_run_e_filtros() -> None:
    assert is_article_relevant("Zero-day CVE-2026-1000 in Linux firewall", "Patch released") is True
    res = evaluate_article_filter(
        "Linux firewall sponsored webinar",
        "Conteudo tecnico",
        whitelist=["linux"],
        blacklist=["sponsored"],
    )
    assert res.approved is False

    article = ExtractedArticle(
        url="https://example.com/post",
        final_url="https://example.com/post",
        dominio="example.com",
        titulo="Falha critica em firewall corporativo exige patch imediato",
        descricao="Analise de impacto operacional e medidas de mitigacao.",
        texto="Analise detalhada sobre mitigacao de falhas em firewall e segmentacao de rede.",
    )
    rascunho = step_3_generate(article, dry_run=True)
    rascunho_final, _, preflight = step_4_validate(rascunho, dry_run=True, article_url=article.final_url)
    assert rascunho_final.corpo
    # Em dry-run ha [CONFIRMAR: ...] proposital que bloqueia publicacao automatica
    assert preflight.liberado is False
    assert (ROOT_DIR / "src").is_dir()


def test_secret_masking_filter_httpx_url() -> None:
    import logging

    flt = SecretMaskingFilter()
    rec = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg='HTTP Request: GET https://api.telegram.org/bot%s/getMe "HTTP/1.1 200 OK"',
        args=("123456789:AAFakeSecretTokenXYZ",),
        exc_info=None,
    )
    assert flt.filter(rec) is True
    rendered = rec.getMessage()
    assert "123456789:AAFakeSecretTokenXYZ" not in rendered
    assert "HTTP/1.1 200 OK" in rendered
    assert "123456...nXYZ" in rendered


def test_layout_painel_limpo_e_abas() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT_DIR / "src" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "Status das APIs" not in html
    assert "<th>Relevância</th>" in html
    assert "viral_score" in app_js
    assert '<link rel="icon" type="image/jpeg" href="/static/logo.jpg" />' in html
    assert '<img src="/static/logo.jpg" alt="NewPostDin" class="brand-logo" />' in html
    assert '<div class="brand-badge">NP</div>' not in html
    assert ".brand-logo" in css
    brand_logo_block = css.split(".brand-logo", 1)[1].split("}", 1)[0]
    for prop in (
        "width: 44px;",
        "height: 44px;",
        "min-width: 44px;",
        "max-width: 44px;",
        "min-height: 44px;",
        "max-height: 44px;",
        "object-fit: cover;",
        "border-radius: 10px;",
        "display: block;",
        "flex-shrink: 0;",
    ):
        assert prop in brand_logo_block
    for tab_label in (
        "Painel",
        "Integrações &amp; Chaves",
        "Redes Sociais",
        "Fontes &amp; Filtros",
        "Decidir Depois",
        "Histórico",
        "Tom Editorial",
    ):
        assert tab_label in html


def test_panel_navigation_groups_tabs_keyboard_and_history() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT_DIR / "src" / "web" / "static" / "styles.css").read_text(encoding="utf-8")

    assert 'aria-labelledby="tab-group-operation">' in html
    assert 'id="tab-group-operation">Operação</h2>' in html
    assert 'aria-labelledby="tab-group-settings">' in html
    assert 'id="tab-group-settings">Configurações</h2>' in html
    operation_group = html.split('id="tab-group-operation">', 1)[1].split("</section>", 1)[0]
    settings_group = html.split('id="tab-group-settings">', 1)[1].split("</section>", 1)[0]
    assert all(f'data-tab="{tab}"' in operation_group for tab in ("painel", "decidir", "historico"))
    assert all(f'data-tab="{tab}"' in settings_group for tab in ("chaves", "redes", "fontes", "editorial"))
    for tab in ("painel", "decidir", "historico", "chaves", "redes", "fontes", "editorial"):
        assert f'data-tab="{tab}" role="tab" aria-controls="tab-{tab}"' in html
        assert f'id="tab-{tab}" class="tab-panel' in html

    assert 'aria-selected="true" tabindex="0">Painel</button>' in html
    assert 'aria-labelledby="tab-button-historico" tabindex="0" hidden' in html
    for key in ("ArrowDown", "ArrowRight", "ArrowUp", "ArrowLeft", "Home", "End"):
        assert f'event.key === "{key}"' in app_js
    assert 'tabButton.setAttribute("aria-selected", String(active))' in app_js
    assert "panel.hidden = !active" in app_js
    assert 'group.classList.toggle("active", group.contains(button))' in app_js
    assert "if (moveFocus) button.focus()" in app_js
    assert 'panelTabs.find((tabButton) => tabButton.dataset.tab === button.dataset.tab)' in app_js
    assert ".workspace-layout" in css
    assert ".tab-group.active" in css
    assert '.tab-btn[aria-selected="true"]' in css
    assert ".tab-btn:focus-visible" in css
    assert ".tab-panel[hidden]" in css
    assert "@media (max-width: 900px)" in css
    assert "@media (max-width: 520px)" in css


def test_destructive_actions_have_accessible_confirmation_and_busy_feedback() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT_DIR / "src" / "web" / "static" / "styles.css").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'role="alertdialog" aria-modal="true" aria-labelledby="confirm-title"' in html
    assert 'id="confirm-cancel" class="btn btn-secondary">Cancelar</button>' in html
    assert 'id="confirm-accept" class="btn btn-danger">Confirmar</button>' in html
    assert 'id="action-status" class="sr-only" role="status" aria-live="polite"' in html
    assert app_js.count("const confirmed = await confirmDestructiveAction({") == 3
    assert app_js.count("await runButtonAction(") == 3
    assert 'event.key === "Escape"' in app_js
    assert 'event.key !== "Tab"' in app_js
    assert "trigger.focus()" in app_js
    assert 'button.setAttribute("aria-busy", "true")' in app_js
    assert 'button.removeAttribute("aria-busy")' in app_js
    assert ".button-spinner" in css
    assert ".btn:focus-visible" in css


def test_resumo_de_integracoes_no_painel_tem_atalhos_de_configuracao() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT_DIR / "src" / "web" / "static" / "styles.css").read_text(encoding="utf-8")

    panel = html.split('<section id="tab-painel"', 1)[1].split("</section>", 1)[0]
    assert 'aria-label="Configurações de integrações"' in panel
    for name in ("Gemini", "Telegram", "LinkedIn", "Bluesky", "Dev.to", "X"):
        assert f">{name}</span>" in panel
    assert panel.count('data-tab="chaves"') == 2
    assert panel.count('data-tab="redes"') == 4
    for network in ("linkedin", "bluesky", "x"):
        assert f'id="integration-status-{network}"' in panel
        assert 'class="integration-state is-unknown"' in panel
    assert 'querySelectorAll(".tab-btn, .integration-shortcut")' in app_js
    assert 'typeof paused === "boolean"' in app_js
    assert '"Estado desconhecido"' in app_js
    assert 'setIntegrationPauseState(network, states?.[network]?.paused)' in app_js
    assert 'setIntegrationPauseState(network, res.paused)' in app_js
    assert ".integration-shortcuts" in css
    assert "@media (max-width: 620px)" in css


def test_indicador_gemini_reflete_resultado_simulado_sem_promover_resposta_invalida() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="integration-status-gemini">Não verificado</span>' in html
    start = app_js.index("function integrationTestIndicatorStatus(result) {")
    end = app_js.index("\n}\n", start) + 2
    helper = app_js[start:end]
    script = helper + """
const results = [
  integrationTestIndicatorStatus(null),
  integrationTestIndicatorStatus({}),
  integrationTestIndicatorStatus({ok: true}),
  integrationTestIndicatorStatus({ok: false}),
  integrationTestIndicatorStatus({ok: "true"}),
];
process.stdout.write(JSON.stringify(results));
"""
    completed = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8")
    assert json.loads(completed.stdout) == [
        {"label": "Não verificado", "className": "is-unknown"},
        {"label": "Não verificado", "className": "is-unknown"},
        {"label": "Teste aprovado", "className": "is-success"},
        {"label": "Falha no teste", "className": "is-error"},
        {"label": "Não verificado", "className": "is-unknown"},
    ]
    assert 'if (service === "gemini") updateGeminiTestIndicator(res)' in app_js
    assert 'if (service === "gemini") updateGeminiTestIndicator(null)' in app_js


def test_indicador_telegram_reflete_resultado_manual_simulado() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="integration-status-telegram">Não verificado</span>' in html
    start = app_js.index("function integrationTestIndicatorStatus(result) {")
    end = app_js.index("\n}\n", start) + 2
    script = app_js[start:end] + """
const results = [
  integrationTestIndicatorStatus({ok: true}),
  integrationTestIndicatorStatus({ok: false}),
  integrationTestIndicatorStatus(null),
  integrationTestIndicatorStatus({ok: 1}),
];
process.stdout.write(JSON.stringify(results));
"""
    completed = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8")
    assert json.loads(completed.stdout) == [
        {"label": "Teste aprovado", "className": "is-success"},
        {"label": "Falha no teste", "className": "is-error"},
        {"label": "Não verificado", "className": "is-unknown"},
        {"label": "Não verificado", "className": "is-unknown"},
    ]
    assert 'if (service === "telegram") updateTelegramTestIndicator(res)' in app_js
    assert 'if (service === "telegram") updateTelegramTestIndicator(null)' in app_js
    assert 'updateIntegrationTestIndicator("telegram", result)' in app_js


def test_indicador_devto_reflete_resultado_manual_simulado() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="integration-status-devto">Não verificado</span>' in html
    start = app_js.index("function integrationTestIndicatorStatus(result) {")
    end = app_js.index("\n}\n", start) + 2
    script = app_js[start:end] + """
const results = [
  integrationTestIndicatorStatus({ok: true}),
  integrationTestIndicatorStatus({ok: false}),
  integrationTestIndicatorStatus(null),
  integrationTestIndicatorStatus({ok: "false"}),
];
process.stdout.write(JSON.stringify(results));
"""
    completed = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8")
    assert json.loads(completed.stdout) == [
        {"label": "Teste aprovado", "className": "is-success"},
        {"label": "Falha no teste", "className": "is-error"},
        {"label": "Não verificado", "className": "is-unknown"},
        {"label": "Não verificado", "className": "is-unknown"},
    ]
    assert 'if (service === "devto") updateDevtoTestIndicator(res)' in app_js
    assert 'if (service === "devto") updateDevtoTestIndicator(null)' in app_js
    assert 'updateIntegrationTestIndicator("devto", result)' in app_js


def test_indicador_teste_linkedin_separado_do_estado_de_pausa() -> None:
    html = (ROOT_DIR / "src" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT_DIR / "src" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="integration-status-linkedin">Estado desconhecido</span>' in html
    assert 'id="integration-test-status-linkedin">Não verificado</span>' in html
    start = app_js.index("function integrationTestIndicatorStatus(result) {")
    end = app_js.index("\n}\n", start) + 2
    script = app_js[start:end] + """
const results = [
  integrationTestIndicatorStatus({ok: true}),
  integrationTestIndicatorStatus({ok: false}),
  integrationTestIndicatorStatus(undefined),
  integrationTestIndicatorStatus({ok: "true"}),
];
process.stdout.write(JSON.stringify(results));
"""
    completed = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8")
    assert json.loads(completed.stdout) == [
        {"label": "Teste aprovado", "className": "is-success"},
        {"label": "Falha no teste", "className": "is-error"},
        {"label": "Não verificado", "className": "is-unknown"},
        {"label": "Não verificado", "className": "is-unknown"},
    ]
    assert 'updateIntegrationTestIndicator("linkedin", result, "integration-test-status-linkedin")' in app_js
    assert 'if (service === "linkedin") updateLinkedInTestIndicator(res)' in app_js
    assert 'if (service === "linkedin") updateLinkedInTestIndicator(null)' in app_js
    assert 'setIntegrationPauseState(network, res.paused)' in app_js


def test_modo_simulacao_zero_efeitos_colaterais(tmp_path: Path, monkeypatch) -> None:
    import src.pipeline as pipeline_mod
    from src.ingest.rss_fetcher import FeedItem, FeedResult

    feeds_yaml = tmp_path / "feeds.yaml"
    feeds_yaml.write_text(
        'feeds:\n  - name: "TestFeed"\n    url: "https://example.com/feed.xml"\n    category: "seginfo"\n    enabled: true\n',
        encoding="utf-8",
    )
    fake_output = tmp_path / "output"
    fake_output.mkdir()
    fake_db_path = tmp_path / "test.db"

    monkeypatch.setattr(pipeline_mod, "FEEDS_PATH", feeds_yaml)
    monkeypatch.setattr(pipeline_mod, "OUTPUT_DIR", fake_output)
    monkeypatch.setattr(
        pipeline_mod,
        "fetch_feed_with_cache",
        lambda url, source_name="": FeedResult(
            feed_url=url,
            items=[
                FeedItem(
                    title="Critical Linux CVE-2026-9999 patched",
                    url="https://example.com/linux-cve",
                    summary="Security advisory explaining patch for Linux kernel.",
                    source="TestFeed",
                )
            ],
        ),
    )

    res = pipeline_mod.run_simulation_preview(feeds_path=feeds_yaml)
    assert res["ok"] is True
    assert res["mode"] == "simulation"
    assert res["matched_items"] == 1
    assert res["draft"] is not None
    assert "Critical Linux" in res["draft"]["titulo"]
    assert list(fake_output.iterdir()) == []
    assert not fake_db_path.exists()


def test_telegram_3_botoes_reconciliacao_e_offset(tmp_path: Path, monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod
    from src.db.database import Database

    db = Database(tmp_path / "tg.db")
    out_dir = tmp_path / "output"
    out_dir.mkdir()

    def _create_post(slug: str) -> tuple[int, Path]:
        art_url = f"https://example.com/{slug}"
        db.upsert_article(art_url, f"Titulo {slug}", source="RSS")
        art = db.get_next_pending_article()
        assert art is not None
        md = out_dir / f"20261205-{slug}.md"
        md.write_text(f"# Titulo {slug}\n\n- **Preflight:** LIBERADO\n\n---\n\nTexto valido para {slug}.", encoding="utf-8")
        pid = db.save_post(art["id"], f"Titulo {slug}", f"Gancho {slug}", f"Corpo longo o suficiente para {slug} passar validacao.", "awaiting_telegram", True, str(md))
        db.mark_article_status(art["id"], "processed")
        return pid, md

    pid_approve, md_approve = _create_post("aprovar")
    pid_defer, md_defer = _create_post("adiar")
    pid_reject, md_reject = _create_post("reprovar")

    calls: list[tuple[str, dict]] = []

    def fake_tg_call(client, token, method, payload, timeout_s=15.0):
        calls.append((method, payload))
        return {"ok": True, "result": {}}

    monkeypatch.setattr(tg_mod, "_tg_call", fake_tg_call)
    monkeypatch.setattr(tg_mod, "publish_post", lambda body: "urn:li:share:999")

    # 1) Clique em Aprovar
    tg_mod._handle_callback(
        None,
        "123456:fake",
        "8030083340",
        {
            "id": "cb1",
            "data": f"approve:{tg_mod.short_file_id(md_approve.name)}",
            "message": {"message_id": 101, "chat": {"id": "8030083340"}},
        },
        out_dir,
        db,
        set(),
    )
    assert not md_approve.exists()
    assert db.get_post(pid_approve)["status"] == "published"
    edit_approve = [p for m, p in calls if m == "editMessageText"][-1]
    assert edit_approve["text"] == f"✅ Publicado no LinkedIn (urn:li:share:999): {md_approve.name}"
    assert edit_approve["disable_web_page_preview"] is True
    assert edit_approve["reply_markup"] == {"inline_keyboard": []}

    # 2) Clique em Decidir depois (mantem .md intacto!)
    tg_mod._handle_callback(
        None,
        "123456:fake",
        "8030083340",
        {
            "id": "cb2",
            "data": f"defer:{tg_mod.short_file_id(md_defer.name)}",
            "message": {"message_id": 102, "chat": {"id": "8030083340"}},
        },
        out_dir,
        db,
        set(),
    )
    assert md_defer.exists()
    assert db.get_post(pid_defer)["status"] == "deferred"
    edit_defer = [p for m, p in calls if m == "editMessageText"][-1]
    assert edit_defer["text"] == f'⏳ Movido para "Decidir Depois" no painel: {md_defer.name}'
    assert edit_defer["disable_web_page_preview"] is True
    assert edit_defer["reply_markup"] == {"inline_keyboard": []}

    # 3) Clique em Reprovar
    tg_mod._handle_callback(
        None,
        "123456:fake",
        "8030083340",
        {
            "id": "cb3",
            "data": f"reject:{tg_mod.short_file_id(md_reject.name)}",
            "message": {"message_id": 103, "chat": {"id": "8030083340"}},
        },
        out_dir,
        db,
        set(),
    )
    assert not md_reject.exists()
    assert db.get_post(pid_reject)["status"] == "rejected"
    edit_reject = [p for m, p in calls if m == "editMessageText"][-1]
    assert edit_reject["text"] == f"❌ Reprovado e excluído de output/: {md_reject.name}"
    assert edit_reject["disable_web_page_preview"] is True
    assert edit_reject["reply_markup"] == {"inline_keyboard": []}

    # 4) Clique repetido em mensagem antiga/ja processada -> avisa e remove botoes
    calls.clear()
    tg_mod._handle_callback(
        None,
        "123456:fake",
        "8030083340",
        {
            "id": "cb_old",
            "data": f"approve:{tg_mod.short_file_id(md_approve.name)}",
            "message": {"message_id": 101, "chat": {"id": "8030083340"}},
        },
        out_dir,
        db,
        set(),
    )
    methods = [m for m, _ in calls]
    assert "answerCallbackQuery" in methods
    assert "editMessageReplyMarkup" in methods

    # 5) Reconciliacao importa arquivo orfao em output/ e persiste offset
    orphan = out_dir / "20261205-orfao.md"
    orphan.write_text("# Orfao\n\n---\n\nConteudo de rascunho orfao para revisar depois.", encoding="utf-8")
    summary = tg_mod.reconcile_telegram_messages(out_dir, db)
    assert summary["imported_orphans"] == 1
    assert len(db.list_deferred_posts()) == 2


def test_telegram_approve_all_persists_each_channel_and_retries_only_failure(
    tmp_path: Path, monkeypatch
) -> None:
    import src.review.telegram_bot as tg_mod
    from src.db.database import Database
    from src.publish.base import PublishResult, PublisherError

    db = Database(tmp_path / "multi.db")
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    md = out_dir / "20261230-multi.md"
    md.write_text("# Multi\n\n---\n\nTexto narrativo para as duas redes.", encoding="utf-8")
    db.upsert_article("https://example.test/multi", "Multi", source="Test")
    article = db.get_next_pending_article()
    assert article is not None
    post_id = db.save_post(
        article["id"], "Multi", "Hook", "Texto narrativo para as duas redes.",
        "awaiting_telegram", True, str(md), "Resumo curto para Bluesky",
    )
    db.mark_article_status(article["id"], "processed")

    calls: list[str] = []
    fail_bluesky = True

    def fake_publish(platform: str, body: str, short_social: str = "") -> PublishResult:
        nonlocal fail_bluesky
        calls.append(platform)
        if platform == "bluesky" and fail_bluesky:
            raise PublisherError("bluesky", "fake network error")
        assert short_social == "Resumo curto para Bluesky"
        return PublishResult(platform, f"{platform}-id")

    monkeypatch.setattr(tg_mod, "_publish_to_channel", fake_publish)
    answers: list[dict] = []
    monkeypatch.setattr(
        tg_mod,
        "_tg_call",
        lambda client, token, method, payload, timeout_s=15.0: answers.append(payload)
        or {"ok": True, "result": {}},
    )
    callback = {
        "id": "cb-multi",
        "data": f"approve_all:{tg_mod.short_file_id(md.name)}",
        "message": {"message_id": 77, "chat": {"id": "owner-chat"}},
    }

    tg_mod._handle_callback(None, "fake", "owner-chat", callback, out_dir, db, {md.name})
    status = json.loads(db.get_post(post_id)["publication_status_json"])
    assert calls == ["linkedin", "bluesky", "x"]
    assert status["linkedin"]["status"] == "published"
    assert status["bluesky"]["status"] == "failed"
    assert status["x"]["status"] == "published"
    assert md.exists()
    assert any("Publicação parcial" in item.get("text", "") for item in answers)

    fail_bluesky = False
    calls.clear()
    callback["id"] = "cb-retry"
    tg_mod._handle_callback(None, "fake", "owner-chat", callback, out_dir, db, {md.name})
    status = json.loads(db.get_post(post_id)["publication_status_json"])
    assert calls == ["bluesky"]
    assert status["bluesky"]["status"] == "published"
    assert status["x"]["status"] == "published"
    assert not md.exists()

    monkeypatch.setattr(tg_mod, "_load_telegram_config", lambda: ("123456:fake", "8030083340"))
    calls.clear()

    def fake_get_updates(client, token, method, payload, timeout_s=15.0):
        if method == "getUpdates":
            return {
                "ok": True,
                "result": [
                    {
                        "update_id": 555,
                        "callback_query": {
                            "id": "cb_stale",
                            "data": f"approve:{tg_mod.short_file_id('inexistente.md')}",
                            "message": {"message_id": 77, "chat": {"id": "8030083340"}},
                        },
                    }
                ],
            }
        return {"ok": True, "result": {}}

    monkeypatch.setattr(tg_mod, "_tg_call", fake_get_updates)
    processed = tg_mod.poll_telegram_updates_once(out_dir, db, timeout_s=0)
    assert processed == 1
    assert db.get_state("telegram_update_offset") == "556"


def test_decidir_depois_crud_e_anti_traversal(tmp_path: Path, monkeypatch) -> None:
    import src.web.services as svc
    from src.db.database import Database

    db = Database(tmp_path / "def.db")
    out_dir = tmp_path / "output"
    out_dir.mkdir()
    md = out_dir / "20261205-post.md"
    md.write_text("# Titulo Inicial\n\n---\n\nGancho inicial forte e direto.\n\nCorpo tecnico detalhado para testar edicao e publicacao.", encoding="utf-8")
    db.upsert_article("https://example.com/a1", "Artigo 1", source="RSS")
    art = db.get_next_pending_article()
    pid = db.save_post(art["id"], "Titulo Inicial", "Gancho inicial forte e direto.", "Corpo tecnico detalhado para testar edicao e publicacao.", "deferred", True, str(md))

    # Path traversal bloqueado
    try:
        svc._resolve_post_md_path("../../.env", output_dir=out_dir)
        assert False, "Deveria bloquear path traversal"
    except ValueError:
        pass

    # Edicao valida
    updated = svc.update_deferred_item(
        pid,
        content="Novo gancho tecnico sem cliches.\n\nNovo corpo tecnico validado com mais de quarenta caracteres para preflight.",
        titulo="Titulo Atualizado",
        db=db,
        output_dir=out_dir,
    )
    assert updated["titulo"] == "Titulo Atualizado"
    assert "Novo gancho tecnico" in md.read_text(encoding="utf-8")

    # Publicacao no LinkedIn mockada apaga .md e marca published
    monkeypatch.setattr(svc, "publish_post", lambda body: "urn:li:share:12345")
    pub = svc.publish_deferred_item(pid, db=db, output_dir=out_dir)
    assert pub["ok"] is True
    assert pub["linkedin_post_id"] == "urn:li:share:12345"
    assert not md.exists()
    assert db.get_post(pid)["status"] == "published"

    # Rejeicao apaga .md e marca rejected
    md2 = out_dir / "20261205-post2.md"
    md2.write_text("# Outro\n\n---\n\nGancho suficiente aqui.\n\nCorpo suficientemente longo para teste de rejeicao.", encoding="utf-8")
    pid2 = db.save_post(art["id"], "Outro", "Gancho suficiente aqui.", "Corpo suficientemente longo para teste de rejeicao.", "deferred", True, str(md2))
    rej = svc.reject_deferred_item(pid2, db=db, output_dir=out_dir)
    assert rej["ok"] is True
    assert not md2.exists()
    assert db.get_post(pid2)["status"] == "rejected"


def test_descoberta_feeds_anti_ssrf(monkeypatch) -> None:
    import src.web.services as svc
    from src.web.services import _FeedSuggestionRaw, _validate_candidate_feed

    # Bloqueia localhost, metadados AWS e esquema nao-HTTP
    for evil_url in (
        "http://127.0.0.1/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "http://intranet.internal/rss",
    ):
        cand = _FeedSuggestionRaw(name="Evil", url=evil_url, category="seginfo")
        assert _validate_candidate_feed(cand, existing_urls=set()) is None

    # Feed publico valido com XML real passa
    sample_rss = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>SecFeed</title>
      <item><title>CVE-2026-0001</title><link>https://example.org/1</link></item>
    </channel></rss>"""

    monkeypatch.setattr(svc, "is_blocked_host", lambda host, resolve_dns=True: False)
    monkeypatch.setattr(
        svc,
        "_safe_get_bytes",
        lambda url, accept="", timeout_s=6.0, max_bytes=524288: (url, "application/rss+xml", sample_rss),
    )
    ok_cand = _FeedSuggestionRaw(name="SecFeed", url="https://example.org/feed.xml", category="seginfo")
    valid = _validate_candidate_feed(ok_cand, existing_urls=set())
    assert valid is not None
    assert valid["items_count"] == 1
    assert valid["sample_title"] == "CVE-2026-0001"


def test_http_endpoints_simulacao_deferred_e_lifespan(tmp_path: Path, monkeypatch) -> None:
    import src.web.app as web_app
    import src.web.services as svc

    monkeypatch.setenv("NEWPOSTDIN_DISABLE_LISTENER", "1")
    monkeypatch.setattr(web_app, "reconcile_telegram_messages", lambda *a, **kw: {"promoted_deferred": 0, "imported_orphans": 0, "removed_stale_files": 0, "telegram_buttons_cleared": 0})
    monkeypatch.setattr(
        svc,
        "run_simulation_preview",
        lambda: {
            "ok": True,
            "mode": "simulation",
            "scanned_feeds": 1,
            "scanned_items": 2,
            "matched_items": 1,
            "selected_article": {"title": "Teste", "url": "https://example.com", "source": "RSS", "dominio": "example.com"},
            "filter": {"matched_whitelist": ["linux"]},
            "draft": {"titulo": "Teste", "post_text": "Gancho\n\nCorpo"},
            "message": "Preview ok",
        },
    )
    monkeypatch.setattr(svc, "list_deferred_items", lambda: [])

    with TestClient(app) as live_client:
        sim = live_client.post("/api/pipeline/run", json={"mode": "simulation"})
        assert sim.status_code == 200
        assert sim.json()["mode"] == "simulation"
        assert sim.json()["draft"]["titulo"] == "Teste"

        deferred = live_client.get("/api/deferred")
        assert deferred.status_code == 200
        assert deferred.json() == {"items": []}

        bad_discover = live_client.post("/api/feeds/discover", json={"theme": "x"})
        assert bad_discover.status_code == 422


def test_telegram_recibos_curtos_substituem_rascunho_longo(tmp_path: Path, monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod
    from src.db.database import Database

    db = Database(tmp_path / "receipts.db")
    out_dir = tmp_path / "output"
    out_dir.mkdir()

    long_marker = "PARAGRAFO_LONGO_DO_RASCUNHO_QUE_NAO_DEVE_PERMANECER"
    long_url = "https://example.com/artigo-tecnico-extenso"
    actions_cases = [
        ("approve", "20261207-aprovar.md", 201, "✅ Publicado no LinkedIn (urn:li:ugcPost:777): 20261207-aprovar.md"),
        ("defer", "20261207-adiar.md", 202, '⏳ Movido para "Decidir Depois" no painel: 20261207-adiar.md'),
        ("reject", "20261207-reprovar.md", 203, "❌ Reprovado e excluído de output/: 20261207-reprovar.md"),
    ]

    monkeypatch.setattr(tg_mod, "publish_post", lambda body: "urn:li:ugcPost:777")

    for action, fname, msg_id, expected_receipt in actions_cases:
        md = out_dir / fname
        md.write_text(
            f"# Titulo {action}\n\n---\n\n{long_marker}\n\nSegundo paragrafo com link {long_url}\n\n#SegInfo #Linux",
            encoding="utf-8",
        )
        db.upsert_article(f"https://example.com/{action}", f"Artigo {action}", source="RSS")
        art = db.get_next_pending_article()
        assert art is not None
        db.save_post(art["id"], f"Titulo {action}", "Gancho", long_marker, "awaiting_telegram", True, str(md))
        db.mark_article_status(art["id"], "processed")

        calls: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            tg_mod,
            "_tg_call",
            lambda client, token, method, payload, timeout_s=15.0, _calls=calls: _calls.append((method, payload))
            or {"ok": True, "result": {}},
        )

        tg_mod._handle_callback(
            None,
            "123456:fake",
            "8030083340",
            {
                "id": f"cb_{action}",
                "data": f"{action}:{tg_mod.short_file_id(fname)}",
                "message": {"message_id": msg_id, "chat": {"id": "8030083340"}},
            },
            out_dir,
            db,
            {fname},
        )

        edit_calls = [payload for method, payload in calls if method == "editMessageText"]
        assert len(edit_calls) == 1
        payload = edit_calls[0]
        assert payload["chat_id"] == "8030083340"
        assert payload["message_id"] == msg_id
        assert payload["text"] == expected_receipt
        assert "\n" not in payload["text"]
        assert long_marker not in payload["text"]
        assert long_url not in payload["text"]
        assert payload["disable_web_page_preview"] is True
        assert payload["reply_markup"] == {"inline_keyboard": []}


def test_telegram_review_card_shows_viral_score(tmp_path: Path, monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod

    md_path = tmp_path / "ranked.md"
    md_path.write_text("# Ranking\n\n---\n\nPost técnico.", encoding="utf-8")
    calls: list[dict] = []

    def fake_tg_call(client, token, method, payload, timeout_s=15.0):
        calls.append(payload)
        return {"ok": True, "result": {"message_id": 123}}

    monkeypatch.setattr(tg_mod, "_tg_call", fake_tg_call)

    message_id = tg_mod._send_for_review(
        None,
        "token",
        "chat",
        md_path,
        viral_score=76.5,
        viral_signals_json='{"hn_item_id":77,"hn_score":60,"hn_comments":12}',
    )

    assert message_id == 123
    assert calls[0]["text"].startswith("📊 Relevância: 76.5/100 • HN 60 pontos, 12 comentários")
    buttons = calls[0]["reply_markup"]["inline_keyboard"]
    assert any(button["callback_data"].startswith("approve_x:") for row in buttons for button in row)


def test_review_pending_posts_sends_top_n_by_score(tmp_path: Path, monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod

    output = tmp_path / "output"
    output.mkdir()
    for name in ("low", "high", "middle", "deferred", "article-published"):
        (output / f"{name}.md").write_text(f"# {name}\n\n---\n\nPost.", encoding="utf-8")

    scores = {
        "low.md": (10.0, 1, "ready"),
        "high.md": (90.0, 2, "ready"),
        "middle.md": (50.0, 3, "ready"),
        "deferred.md": (100.0, 4, "deferred"),
        "article-published.md": (110.0, 5, "ready", "published"),
    }

    class FakeDatabase:
        def get_post_by_filename(self, filename):
            values = scores[filename]
            score, post_id, status = values[:3]
            article_status = values[3] if len(values) > 3 else "processed"
            return {
                "id": post_id,
                "viral_score": score,
                "viral_signals_json": "{}",
                "status": status,
                "article_status": article_status,
            }

    sent: list[str] = []
    monkeypatch.setenv("TOP_N_PER_CYCLE", "2")
    monkeypatch.setattr(tg_mod, "_load_telegram_config", lambda: ("token", "chat"))
    monkeypatch.setattr(tg_mod, "_send_for_review", lambda _client, _token, _chat, path, **_kwargs: sent.append(path.name) or 1)
    monkeypatch.setattr(tg_mod, "_poll_until_resolved", lambda *_args, **_kwargs: None)

    reviewed = tg_mod.review_pending_posts(output, db=FakeDatabase())

    assert reviewed == 2
    assert sent == ["high.md", "middle.md"]


def test_telegram_card_ignores_nonfinite_score_and_malformed_hn_values(tmp_path: Path, monkeypatch) -> None:
    import src.review.telegram_bot as tg_mod

    md_path = tmp_path / "malformed.md"
    md_path.write_text("# Test\n\n---\n\nPost.", encoding="utf-8")
    sent: list[dict] = []
    monkeypatch.setattr(
        tg_mod,
        "_tg_call",
        lambda _client, _token, _method, payload, **_kwargs: sent.append(payload) or {"result": {"message_id": 1}},
    )

    tg_mod._send_for_review(
        None,
        "token",
        "chat",
        md_path,
        viral_score=float("nan"),
        viral_signals_json='{"hn_item_id":77,"hn_score":"bad","hn_comments":null}',
    )

    assert "Relevância" not in sent[0]["text"]

    tg_mod._send_for_review(
        None,
        "token",
        "chat",
        md_path,
        viral_score=76.5,
        viral_signals_json='{"hn_item_id":77,"hn_score":"bad","hn_comments":null}',
    )

    assert sent[1]["text"].startswith("📊 Relevância: 76.5/100 • HN 0 pontos, 0 comentários")
