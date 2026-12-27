"""Servidor FastAPI local do NewPostDin vinculado estritamente a 127.0.0.1:8000."""

from __future__ import annotations

import asyncio
import hashlib
import contextlib
import hmac
import json
import logging
import os
import re
import socket
import sys
import time
import threading
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.agent.healthcheck import install_secret_log_filter
from src.db.database import Database
from src.ingest.filters import (
    evaluate_article_filter,
    load_filters,
    reset_default_filters,
    save_filters,
)
from src.review.telegram_bot import (
    configure_telegram_webhook,
    poll_telegram_updates_once,
    process_telegram_webhook_update,
    reconcile_telegram_messages,
)
from src.web.services import (
    ENV_PATH,
    OUTPUT_DIR,
    FeedEntry,
    attach_web_log_handler,
    discover_feeds_with_ai,
    discover_telegram_chats,
    get_env_overview,
    list_deferred_items,
    list_feeds,
    log_buffer,
    pipeline_manager,
    publish_deferred_item,
    read_editorial_voice,
    read_env_raw,
    reject_deferred_item,
    reset_editorial_voice,
    safe_read_output_post,
    sanitize_log_message,
    save_editorial_voice,
    save_env_config,
    save_feeds,
    sync_deferred_items,
    test_gemini_connection,
    test_linkedin_connection,
    test_telegram_connection,
    test_bluesky_connection,
    test_devto_connection,
    create_x_oauth_authorization,
    complete_x_oauth_authorization,
    test_x_connection,
    update_deferred_item,
)

HOST = "127.0.0.1"
PORT = 8000
STATIC_DIR = Path(__file__).resolve().parent / "static"

attach_web_log_handler()
_listener_logger = logging.getLogger("src.web.telegram_listener")


async def _telegram_polling_loop(stop_event: asyncio.Event) -> None:
    """Listener contínuo em background para botões inline do Telegram."""
    while not stop_event.is_set():
        try:
            load_dotenv(dotenv_path=ENV_PATH, override=False)
            token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
            chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
            if not token or not chat_id:
                await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                continue
            processed = await asyncio.to_thread(
                poll_telegram_updates_once,
                OUTPUT_DIR,
                None,
                5,
            )
            if processed:
                _listener_logger.info("Telegram: %d clique(s) processado(s) em segundo plano.", processed)
        except asyncio.TimeoutError:
            continue
        except asyncio.CancelledError:
            break
        except Exception as exc:
            _listener_logger.warning("Listener Telegram: %s", sanitize_log_message(str(exc)))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                continue


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    install_secret_log_filter()
    attach_web_log_handler()
    telegram_mode = (os.getenv("TELEGRAM_MODE") or "polling").strip().lower()
    if telegram_mode not in {"polling", "webhook"}:
        raise RuntimeError("TELEGRAM_MODE deve ser polling ou webhook.")
    try:
        if telegram_mode != "webhook":
            summary = await asyncio.to_thread(reconcile_telegram_messages, OUTPUT_DIR, None)
            _listener_logger.info(
                "Reconciliação inicial: promovidos=%d, órfãos=%d, removidos=%d, botões_limpos=%d.",
                summary.get("promoted_deferred", 0),
                summary.get("imported_orphans", 0),
                summary.get("removed_stale_files", 0),
                summary.get("telegram_buttons_cleared", 0),
            )
    except Exception as exc:
        _listener_logger.warning("Falha na reconciliação inicial: %s", sanitize_log_message(str(exc)))

    stop_event = asyncio.Event()
    listener_task: asyncio.Task[None] | None = None
    if telegram_mode == "polling" and os.getenv("NEWPOSTDIN_DISABLE_LISTENER", "0") != "1":
        listener_task = asyncio.create_task(_telegram_polling_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        if listener_task is not None:
            listener_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listener_task


app = FastAPI(
    title="NewPostDin — Painel Local",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=_lifespan,
)


_SESSION_COOKIE = "newpostdin_session"
_SESSION_TTL_SECONDS = 12 * 60 * 60


def _admin_auth_required() -> bool:
    return (os.getenv("APP_REQUIRE_AUTH") or "0").strip().lower() in {"1", "true", "yes"}


def _valid_admin_session(request: Request) -> bool:
    secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    token = request.cookies.get(_SESSION_COOKIE, "")
    try:
        timestamp_text, username, supplied_signature = token.split(".", 2)
        timestamp = int(timestamp_text)
    except (ValueError, AttributeError):
        return False
    expected_user = (os.getenv("APP_ADMIN_USERNAME") or "admin").strip()
    if not secret or username != expected_user:
        return False
    now = int(time.time())
    if timestamp > now or now - timestamp > _SESSION_TTL_SECONDS:
        return False
    payload = f"{timestamp}.{username}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied_signature, expected)


def _enqueue_telegram_pipeline(update_id: int) -> dict[str, Any]:
    function_name = (os.getenv("AWS_LAMBDA_FUNCTION_NAME") or "").strip()
    if not function_name:
        return pipeline_manager.start_real()

    database = Database()
    state_key = f"telegram_pipeline_update_{update_id}"
    if database.get_state(state_key).strip():
        return {"running": True, "status": "queued", "duplicate": True}

    import boto3

    response = boto3.client("lambda").invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=json.dumps({"newpostdin_worker": "run_pipeline", "update_id": update_id}).encode("utf-8"),
    )
    if int(response.get("StatusCode", 0)) != 202:
        raise RuntimeError("AWS Lambda nÃ£o aceitou a tarefa do pipeline.")
    database.set_state(state_key, "queued")
    return {"running": True, "status": "queued", "update_id": update_id}


@app.get("/login", response_class=HTMLResponse)
async def login_page() -> str:
    return """<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="theme-color" content="#0f172a">
  <meta name="referrer" content="no-referrer">
  <link rel="icon" type="image/jpeg" href="/static/logo.jpg">
  <link rel="stylesheet" href="/static/auth.css">
  <title>Entrar — NewPostDin</title>
</head>
<body>
  <header class="site-header">
    <a class="brand" href="/" aria-label="NewPostDin">
      <img class="brand-logo" src="/static/logo.jpg" alt="">
      <span><strong>NewPostDin</strong><small>Curadoria RSS, redação com Gemini e revisão via Telegram</small></span>
    </a>
    <span class="secure-pill"><i aria-hidden="true"></i>Backend AWS HTTPS</span>
  </header>
  <main class="auth-layout">
    <section class="auth-intro">
      <p class="eyebrow">PAINEL EDITORIAL</p>
      <h1>Acesse seu espaço de trabalho</h1>
      <p>Entre para gerenciar feeds RSS, filtros, rascunhos e publicações.</p>
      <div class="brand-banner"><img src="/static/logo.jpg" alt="NewPostDin"></div>
    </section>
    <section class="auth-card" aria-labelledby="login-title">
      <h2 id="login-title">Entrar no NewPostDin</h2>
      <p class="card-intro">Use as credenciais configuradas para sua aplicação.</p>
      <form method="post" action="/login">
        <label for="username">Usuário</label>
        <input id="username" name="username" type="text" autocomplete="username" required>
        <label for="password">Senha</label>
        <input id="password" name="password" type="password" autocomplete="current-password" required>
        <button class="primary-button" type="submit">Entrar</button>
      </form>
      <p class="auth-footnote">Sua sessão é protegida e validada pelo backend.</p>
    </section>
  </main>
</body>
</html>"""

@app.post("/login")
async def login(request: Request) -> Any:
    username = (os.getenv("APP_ADMIN_USERNAME") or "admin").strip()
    password = os.getenv("APP_ADMIN_PASSWORD") or ""
    secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    if not password or len(password) < 16 or len(secret) < 32:
        return HTMLResponse("Autenticação não configurada corretamente.", status_code=503)
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    supplied_user = (form.get("username") or [""])[0]
    supplied_password = (form.get("password") or [""])[0]
    valid_user = hmac.compare_digest(supplied_user.encode("utf-8"), username.encode("utf-8"))
    valid_password = hmac.compare_digest(supplied_password.encode("utf-8"), password.encode("utf-8"))
    if not (valid_user and valid_password):
        return HTMLResponse("Usuário ou senha inválidos.", status_code=401)
    timestamp = int(time.time())
    payload = f"{timestamp}.{username}".encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    response = RedirectResponse("/", status_code=303)
    forwarded_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",", 1)[0].strip()
    response.set_cookie(_SESSION_COOKIE, f"{timestamp}.{username}.{signature}", max_age=_SESSION_TTL_SECONDS, httponly=True, secure=forwarded_proto == "https", samesite="strict", path="/")
    return response


@app.post("/logout")
async def logout() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(_SESSION_COOKIE, path="/")
    return response


@app.post("/telegram/webhook")
async def telegram_webhook_endpoint(request: Request) -> dict[str, Any]:
    """Recebe updates do Telegram com o token secreto configurado no webhook."""
    mode = (os.getenv("TELEGRAM_MODE") or "polling").strip().lower()
    if mode != "webhook":
        raise HTTPException(status_code=409, detail="Webhook do Telegram não está habilitado.")

    expected_secret = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    supplied_secret = (request.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    if not expected_secret or not hmac.compare_digest(supplied_secret, expected_secret):
        raise HTTPException(status_code=403, detail="Token secreto do webhook inválido.")

    try:
        update = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.") from exc
    if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
        raise HTTPException(status_code=400, detail="Update do Telegram inválido.")

    try:
        result = await asyncio.to_thread(process_telegram_webhook_update, update, OUTPUT_DIR)
        if result.get("type") == "request_news":
            result["pipeline"] = _enqueue_telegram_pipeline(int(update["update_id"]))
        return result
    except Exception as exc:
        _listener_logger.exception("Falha ao processar update do webhook Telegram.")
        raise HTTPException(status_code=503, detail="Não foi possível processar o update do Telegram.") from exc

@app.post("/api/telegram/webhook/configure")
def configure_telegram_webhook_endpoint(request: Request) -> dict[str, Any]:
    webhook_url = (os.getenv("TELEGRAM_WEBHOOK_URL") or "").strip()
    if not webhook_url:
        request_host = (request.headers.get("host") or "").strip().lower()
        if _is_api_gateway_host(request_host):
            webhook_url = f"https://{request_host}/telegram/webhook"
    secret_token = (os.getenv("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not webhook_url or not secret_token:
        raise HTTPException(status_code=503, detail="A URL e o segredo do webhook precisam estar configurados no ambiente.")
    try:
        result = configure_telegram_webhook(webhook_url, secret_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        _listener_logger.warning("NÃ£o foi possÃ­vel configurar o webhook no Telegram.")
        raise HTTPException(status_code=502, detail="O Telegram nÃ£o aceitou a configuraÃ§Ã£o do webhook.") from exc
    return {"ok": bool(result.get("ok")), "webhook_url": webhook_url, "message": "Webhook do Telegram configurado."}


_ALLOWED_HOSTS = frozenset(
    {f"{HOST}:{PORT}", HOST, f"localhost:{PORT}", "localhost", "testserver"}
)
_ALLOWED_ORIGINS = frozenset(
    {f"http://{HOST}:{PORT}", f"http://localhost:{PORT}", "http://testserver"}
)


def _is_api_gateway_host(host: str) -> bool:
    return re.fullmatch(r"[a-z0-9]+\.execute-api\.us-east-1\.amazonaws\.com", host) is not None


@app.middleware("http")
async def _local_security_middleware(request: Request, call_next: Any) -> Any:
    """Bloqueia DNS rebinding, CSRF cross-origin e injeta headers defensivos."""
    host_header = (request.headers.get("host") or "").strip().lower()
    configured_hosts = {item.strip().lower() for item in (os.getenv("APP_ALLOWED_HOSTS") or "").split(",") if item.strip()}
    if host_header and host_header not in _ALLOWED_HOSTS | configured_hosts and not _is_api_gateway_host(host_header):
        return JSONResponse(status_code=403, content={"detail": "Host não autorizado."})

    # The callback is protected by the one-time encrypted OAuth state cookie.
    # The admin cookie is SameSite=Strict and would not accompany X's cross-site redirect.
    if _admin_auth_required() and request.url.path not in {"/login", "/telegram/webhook", "/api/x/oauth/callback"} and not request.url.path.startswith("/static/"):
        if not _valid_admin_session(request):
            if request.url.path.startswith("/api/") or request.url.path == "/logout":
                return JSONResponse(status_code=401, content={"detail": "Authentication required."})
            return RedirectResponse("/login", status_code=303)

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch and sec_fetch not in ("same-origin", "none"):
            return JSONResponse(status_code=403, content={"detail": "Requisição cross-site bloqueada."})

        origin = (request.headers.get("origin") or "").strip().lower()
        configured_origins = {item.strip().lower() for item in (os.getenv("APP_ALLOWED_ORIGINS") or "").split(",") if item.strip()}
        api_gateway_origin = _is_api_gateway_host(host_header) and origin == f"https://{host_header}"
        api_gateway_null_origin = (
            origin == "null"
            and _is_api_gateway_host(host_header)
            and sec_fetch == "same-origin"
        )
        if (
            origin
            and origin not in _ALLOWED_ORIGINS | configured_origins
            and not api_gateway_origin
            and not api_gateway_null_origin
        ):
            return JSONResponse(status_code=403, content={"detail": "Origem não autorizada."})

        referer = (request.headers.get("referer") or "").strip()
        if referer:
            parsed_ref = urlparse(referer)
            ref_origin = f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
            api_gateway_referer = _is_api_gateway_host(host_header) and ref_origin == f"https://{host_header}"
            if ref_origin not in _ALLOWED_ORIGINS | configured_origins and not api_gateway_referer:
                return JSONResponse(status_code=403, content={"detail": "Referer não autorizado."})

        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > 0:
            ctype = (request.headers.get("content-type") or "").lower()
            is_login_form = request.url.path == "/login" and "application/x-www-form-urlencoded" in ctype
            if "application/json" not in ctype and not is_login_form:
                return JSONResponse(
                    status_code=415,
                    content={"detail": "Content-Type deve ser application/json."},
                )

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    )
    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class EnvUpdateRequest(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)
    clear_keys: list[str] = Field(default_factory=list)


class GeminiTestRequest(BaseModel):
    api_key: str | None = None
    model: str | None = None


class TelegramTestRequest(BaseModel):
    bot_token: str | None = None
    chat_id: str | None = None


class TelegramDiscoverRequest(BaseModel):
    bot_token: str | None = None


class LinkedInTestRequest(BaseModel):
    access_token: str | None = None


class BlueskyTestRequest(BaseModel):
    handle: str | None = None
    app_password: str | None = None


class DevtoTestRequest(BaseModel):
    api_key: str | None = None


class PipelineRunRequest(BaseModel):
    mode: Literal["simulation", "real"] | None = None
    dry_run: bool | None = None


class FeedDiscoverRequest(BaseModel):
    theme: str = Field(..., min_length=2, max_length=200)


class DeferredUpdateRequest(BaseModel):
    titulo: str | None = Field(default=None, max_length=160)
    content: str = Field(..., min_length=20, max_length=10_000)


class DeferredPublishRequest(BaseModel):
    titulo: str | None = Field(default=None, max_length=160)
    content: str | None = Field(default=None, max_length=10_000)


class FeedsSaveRequest(BaseModel):
    feeds: list[FeedEntry]


class FiltersSaveRequest(BaseModel):
    whitelist: list[str] = Field(default_factory=list)
    blacklist: list[str] = Field(default_factory=list)


class FilterSimulateRequest(BaseModel):
    titulo: str = ""
    texto: str = ""
    whitelist: list[str] | None = None
    blacklist: list[str] | None = None


class EditorialSaveRequest(BaseModel):
    content: str = Field(..., min_length=1)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "newpostdin-web",
        "host": HOST,
        "port": PORT,
        "env_exists": ENV_PATH.is_file(),
    }


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    db = Database()
    env_data = get_env_overview()
    configured_map = {f["key"]: f["configured"] for f in env_data["fields"]}
    return {
        "pipeline": pipeline_manager.get_state(),
        "stats": db.get_stats(),
        "posts": db.list_posts(limit=40),
        "articles": db.list_articles(limit=40),
        "configured": {
            "gemini": configured_map.get("GEMINI_API_KEY", False),
            "telegram": bool(
                configured_map.get("TELEGRAM_BOT_TOKEN")
                and configured_map.get("TELEGRAM_CHAT_ID")
            ),
            "linkedin": configured_map.get("LINKEDIN_ACCESS_TOKEN", False),
        },
    }


@app.get("/api/logs")
def get_logs(since: int = Query(default=0, ge=0)) -> dict[str, Any]:
    entries = log_buffer.since(since)
    return {
        "entries": [entry.model_dump() for entry in entries],
        "pipeline": pipeline_manager.get_state(),
    }


@app.post("/api/logs/clear")
def clear_logs() -> dict[str, bool]:
    log_buffer.clear()
    return {"ok": True}


@app.post("/api/pipeline/run")
async def run_pipeline_endpoint(req: PipelineRunRequest) -> dict[str, Any]:
    effective_mode = req.mode or ("simulation" if req.dry_run else "real")
    try:
        if effective_mode == "simulation":
            return await asyncio.to_thread(pipeline_manager.run_simulation)
        state = _enqueue_telegram_pipeline(uuid.uuid4().int)
        return {"ok": True, "mode": "real", "pipeline": state}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/pipeline/simulate")
async def simulate_pipeline_endpoint() -> dict[str, Any]:
    try:
        return await asyncio.to_thread(pipeline_manager.run_simulation)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/output/{filename}")
def get_output_file(filename: str) -> dict[str, str]:
    try:
        return safe_read_output_post(filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/env")
def get_env() -> dict[str, Any]:
    return get_env_overview()


@app.post("/api/env")
def update_env(req: EnvUpdateRequest) -> dict[str, Any]:
    try:
        return save_env_config(req.values, clear_keys=req.clear_keys)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/test/gemini")
def test_gemini_endpoint(req: GeminiTestRequest | None = None) -> dict[str, Any]:
    body = req or GeminiTestRequest()
    return test_gemini_connection(api_key_override=body.api_key, model_override=body.model).model_dump()


@app.post("/api/test/telegram")
def test_telegram_endpoint(req: TelegramTestRequest | None = None) -> dict[str, Any]:
    body = req or TelegramTestRequest()
    return test_telegram_connection(token_override=body.bot_token, chat_id_override=body.chat_id).model_dump()


@app.post("/api/test/linkedin")
def test_linkedin_endpoint(req: LinkedInTestRequest | None = None) -> dict[str, Any]:
    body = req or LinkedInTestRequest()
    return test_linkedin_connection(token_override=body.access_token).model_dump()


@app.post("/api/test/bluesky")
def test_bluesky_endpoint(req: BlueskyTestRequest | None = None) -> dict[str, Any]:
    body = req or BlueskyTestRequest()
    return test_bluesky_connection(handle_override=body.handle, password_override=body.app_password).model_dump()


@app.post("/api/test/devto")
def test_devto_endpoint(req: DevtoTestRequest | None = None) -> dict[str, Any]:
    body = req or DevtoTestRequest()
    return test_devto_connection(api_key_override=body.api_key).model_dump()


@app.post("/api/test/x")
def test_x_endpoint() -> dict[str, Any]:
    return test_x_connection().model_dump()


_X_OAUTH_COOKIE = "newpostdin_x_oauth"


def _x_oauth_redirect_uri(request: Request) -> str:
    configured = (read_env_raw().get("X_REDIRECT_URI") or os.getenv("X_REDIRECT_URI") or "").strip()
    parsed = urlparse(configured)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path != "/api/x/oauth/callback"
    ):
        raise HTTPException(status_code=503, detail="Configure X_REDIRECT_URI com o callback /api/x/oauth/callback.")
    request_host = (request.headers.get("host") or "").split(",", 1)[0].strip().lower()
    request_scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",", 1)[0].strip().lower()
    if parsed.netloc.lower() != request_host or parsed.scheme.lower() != request_scheme:
        raise HTTPException(status_code=400, detail="X_REDIRECT_URI precisa corresponder à origem atual do painel.")
    return configured


@app.get("/api/x/oauth/start")
def start_x_oauth(request: Request) -> RedirectResponse:
    session_secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    try:
        authorization_url, cookie_value = create_x_oauth_authorization(
            _x_oauth_redirect_uri(request), session_secret
        )
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    forwarded_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",", 1)[0].strip()
    response = RedirectResponse(authorization_url, status_code=303)
    response.set_cookie(
        _X_OAUTH_COOKIE, cookie_value, max_age=600, httponly=True,
        secure=forwarded_proto == "https", samesite="lax", path="/api/x/oauth",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/x/oauth/callback")
def finish_x_oauth(
    request: Request,
    code: str | None = Query(default=None, max_length=2048),
    state: str | None = Query(default=None, max_length=256),
    error: str | None = Query(default=None, max_length=100),
) -> RedirectResponse:
    response = RedirectResponse("/?x_oauth=denied" if error else "/?x_oauth=error", status_code=303)
    response.delete_cookie(_X_OAUTH_COOKIE, path="/api/x/oauth")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if error:
        return response
    if not code or not state:
        raise HTTPException(status_code=400, detail="Callback OAuth do X incompleto.")
    session_secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    try:
        complete_x_oauth_authorization(
            code, state, request.cookies.get(_X_OAUTH_COOKIE, ""),
            _x_oauth_redirect_uri(request), session_secret,
        )
    except (ValueError, RuntimeError, OSError):
        response = RedirectResponse("/?x_oauth=error", status_code=303)
        response.delete_cookie(_X_OAUTH_COOKIE, path="/api/x/oauth")
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    response = RedirectResponse("/?x_oauth=connected", status_code=303)
    response.delete_cookie(_X_OAUTH_COOKIE, path="/api/x/oauth")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post("/api/telegram/discover-chat")
def discover_telegram_chat_endpoint(req: TelegramDiscoverRequest | None = None) -> dict[str, Any]:
    body = req or TelegramDiscoverRequest()
    return discover_telegram_chats(token_override=body.bot_token)


@app.get("/api/feeds")
def get_feeds() -> dict[str, Any]:
    return {"feeds": [f.model_dump() for f in list_feeds()]}


@app.put("/api/feeds")
def put_feeds(req: FeedsSaveRequest) -> dict[str, Any]:
    try:
        saved = save_feeds(req.feeds)
        return {"ok": True, "feeds": [f.model_dump() for f in saved]}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/feeds")
def add_feed(feed: FeedEntry) -> dict[str, Any]:
    try:
        current = list_feeds()
        saved = save_feeds([*current, feed])
        return {"ok": True, "feeds": [f.model_dump() for f in saved]}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/feeds/discover")
async def discover_feeds_endpoint(req: FeedDiscoverRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(discover_feeds_with_ai, req.theme)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/deferred")
def get_deferred() -> dict[str, Any]:
    return {"items": list_deferred_items()}


@app.post("/api/deferred/sync")
def sync_deferred() -> dict[str, Any]:
    return sync_deferred_items()


@app.put("/api/deferred/{post_id}")
def put_deferred(post_id: int, req: DeferredUpdateRequest) -> dict[str, Any]:
    try:
        item = update_deferred_item(post_id, content=req.content, titulo=req.titulo)
        return {"ok": True, "item": item}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/deferred/{post_id}/publish")
async def publish_deferred(post_id: int, req: DeferredPublishRequest | None = None) -> dict[str, Any]:
    body = req or DeferredPublishRequest()
    try:
        return await asyncio.to_thread(
            publish_deferred_item,
            post_id,
            body.content,
            body.titulo,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/deferred/{post_id}/reject")
def reject_deferred(post_id: int) -> dict[str, Any]:
    try:
        return reject_deferred_item(post_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/filters")
def get_filters() -> dict[str, Any]:
    return load_filters().model_dump()


@app.put("/api/filters")
def put_filters(req: FiltersSaveRequest) -> dict[str, Any]:
    saved = save_filters(req.whitelist, req.blacklist)
    return {"ok": True, **saved.model_dump()}


@app.post("/api/filters/reset")
def reset_filters_endpoint() -> dict[str, Any]:
    saved = reset_default_filters()
    return {"ok": True, **saved.model_dump()}


@app.post("/api/filters/simulate")
def simulate_filters(req: FilterSimulateRequest) -> dict[str, Any]:
    res = evaluate_article_filter(
        req.titulo,
        req.texto,
        whitelist=req.whitelist,
        blacklist=req.blacklist,
    )
    return res.model_dump()


@app.get("/api/editorial")
def get_editorial() -> dict[str, str]:
    return {"content": read_editorial_voice()}


@app.put("/api/editorial")
def put_editorial(req: EditorialSaveRequest) -> dict[str, Any]:
    try:
        saved = save_editorial_voice(req.content)
        return {"ok": True, "content": saved}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/editorial/reset")
def reset_editorial_endpoint() -> dict[str, Any]:
    content = reset_editorial_voice()
    return {"ok": True, "content": content}


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    install_secret_log_filter()
    if _is_port_in_use(HOST, PORT):
        print(
            f"[AVISO] A porta {PORT} em {HOST} já está em uso. "
            f"Abra http://{HOST}:{PORT} no navegador ou encerre o processo anterior."
        )
        webbrowser.open(f"http://{HOST}:{PORT}")
        sys.exit(0)

    timer = threading.Timer(1.1, webbrowser.open, args=[f"http://{HOST}:{PORT}"])
    timer.daemon = True
    timer.start()

    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
