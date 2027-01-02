"""Servidor FastAPI local do NewPostDin vinculado estritamente a 127.0.0.1:8000."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import contextlib
import hmac
import json
import logging
import os
import re
import secrets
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
from src.db.job_store import JobStore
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
    send_telegram_auth_code,
    send_telegram_message,
)
from src.web.services import (
    ENV_PATH,
    OUTPUT_DIR,
    DuplicateFeedError,
    FeedEntry,
    attach_web_log_handler,
    discover_feeds_with_ai,
    discover_telegram_chats,
    get_env_overview,
    get_social_network_states,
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
    set_social_network_paused,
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

HOST = (os.getenv("NEWPOSTDIN_HOST") or "127.0.0.1").strip()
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
    if not os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        try:
            await asyncio.to_thread(pipeline_manager.resume_pending)
        except Exception as exc:
            _listener_logger.error("Falha ao recuperar a fila: %s", sanitize_log_message(str(exc)))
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
_BOOTSTRAP_COOKIE = "newpostdin_bootstrap"
_CHALLENGE_COOKIE = "newpostdin_auth_challenge"
_AUTH_OWNER_KEY = "auth.owner.v1"
_AUTH_PENDING_ENROLLMENT_KEY = "auth.pending_enrollment.v1"
_AUTH_CODE_TTL_SECONDS = 10 * 60
_PASSWORD_RESET_COOLDOWN_KEY = "auth.password_reset.last_requested_at"
_PASSWORD_RESET_COOLDOWN_SECONDS = 60


def _auth_database() -> Database:
    return Database()


def _auth_owner() -> dict[str, str] | None:
    raw = _auth_database().get_state(_AUTH_OWNER_KEY)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    # Keep legacy owners without a phone visible: bootstrap must not reopen for them.
    return value if isinstance(value, dict) and value.get("email") else None


def _password_valid(password: str) -> bool:
    return (
        len(password) >= 8
        and re.search(r"[A-Z]", password) is not None
        and re.search(r"[a-z]", password) is not None
        and re.search(r"[0-9]", password) is not None
        and re.search(r"[!@#$]", password) is not None
    )


def _password_hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def _challenge_signature(purpose: str, nonce: str) -> str:
    secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    return hmac.new(secret.encode("utf-8"), f"{purpose}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()


def _valid_challenge_cookie(request: Request, purpose: str, cookie_name: str) -> str | None:
    value = request.cookies.get(cookie_name, "")
    try:
        nonce, supplied = value.split(".", 1)
    except ValueError:
        return None
    if not nonce or not hmac.compare_digest(supplied, _challenge_signature(purpose, nonce)):
        return None
    return nonce


def _send_auth_code(code: str, purpose: str) -> None:
    # The owner identity is the single Telegram chat configured for the editorial bot.
    # Email and phone are account identifiers/contact data; verification is by possession
    # of the preconfigured private Telegram chat, avoiding a paid mail delivery service.
    send_telegram_auth_code(code, purpose)


def _new_code() -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    digits = "0123456789"
    chars = [secrets.choice(alphabet), secrets.choice(digits)]
    chars.extend(secrets.choice(alphabet + digits) for _ in range(4))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _normalize_phone(value: str) -> str:
    return re.sub(r"[^0-9+]", "", value)


def _code_digest(nonce: str, code: str) -> str:
    return _challenge_signature(f"code:{nonce}", code)


def _admin_auth_required() -> bool:
    return (os.getenv("APP_REQUIRE_AUTH") or "0").strip().lower() in {"1", "true", "yes"}


def _admin_mfa_required() -> bool:
    return (os.getenv("APP_REQUIRE_MFA") or "0").strip().lower() in {"1", "true", "yes"}


def _login_mfa_ui_enabled() -> bool:
    return _admin_mfa_required() and _auth_owner() is not None


def _mfa_configuration_error(owner: dict[str, str]) -> str | None:
    if not (owner.get("phone") or "").strip():
        return "O MFA está habilitado, mas a conta proprietária não tem telefone cadastrado. Atualize o telefone do proprietário antes de habilitar o MFA."
    load_dotenv(dotenv_path=ENV_PATH, override=False)
    if not (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip() or not (os.getenv("TELEGRAM_CHAT_ID") or "").strip():
        return "O MFA está habilitado, mas o bot Telegram ou o chat privado não está configurado. Configure TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID para esta instalação."
    return None


def _valid_admin_session(request: Request) -> bool:
    secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    token = request.cookies.get(_SESSION_COOKIE, "")
    try:
        timestamp_text, encoded_username, supplied_signature = token.split(".", 2)
        timestamp = int(timestamp_text)
        padding = "=" * (-len(encoded_username) % 4)
        username = base64.urlsafe_b64decode(encoded_username + padding).decode("utf-8")
    except (ValueError, AttributeError, UnicodeDecodeError, binascii.Error):
        return False
    owner = _auth_owner()
    expected_user = (owner or {}).get("email") or "__no_owner_registered__"
    if not secret or username != expected_user:
        return False
    now = int(time.time())
    if timestamp > now or now - timestamp > _SESSION_TTL_SECONDS:
        return False
    if timestamp < int(owner.get("password_changed_at", 0)):
        return False
    payload = f"{timestamp_text}.{encoded_username}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(supplied_signature, expected)


_PIPELINE_STALE_SECONDS = 960


class _PipelineEnqueueError(RuntimeError):
    """Erro ao enfileirar o worker assíncrono na AWS Lambda."""


def _is_active_pipeline_stale(database: Database, now: int | None = None) -> bool:
    raw_ts = database.get_state("telegram_pipeline_active_at").strip()
    if not raw_ts or not raw_ts.isdigit():
        # Legacy queued/running entries written before timestamp tracking (or with
        # corrupted values) must expire instead of wedging future runs forever.
        return True
    current = int(time.time()) if now is None else now
    return (current - int(raw_ts)) > _PIPELINE_STALE_SECONDS


def _enqueue_telegram_pipeline(update_id: int) -> dict[str, Any]:
    function_name = (os.getenv("AWS_LAMBDA_FUNCTION_NAME") or "").strip()
    if not function_name:
        return pipeline_manager.start_real()

    database = Database()
    state_key = f"telegram_pipeline_update_{update_id}"
    update_state = database.get_state(state_key).strip()
    if update_state in {"queued", "running", "completed"}:
        return {
            "running": update_state in {"queued", "running"},
            "status": "queued" if update_state in {"queued", "running"} else "success",
            "duplicate": True,
            "last_message": "Esta solicitação já foi registrada.",
        }

    active_state = database.get_state("telegram_pipeline_active").strip()
    if active_state.startswith(("queued:", "running:")):
        if _is_active_pipeline_stale(database):
            _listener_logger.warning(
                "Estado anterior %r expirou ou estava sem timestamp válido (>%ds); liberando para nova execução (update_id=%s).",
                active_state,
                _PIPELINE_STALE_SECONDS,
                update_id,
            )
            database.set_state("telegram_pipeline_active", "failed")
            database.set_state(
                "telegram_pipeline_last_error",
                "Execução anterior expirou sem confirmação de término.",
            )
        else:
            return {
                "running": True,
                "status": "busy",
                "last_message": "Já existe uma execução em andamento na AWS.",
            }

    import boto3

    db_path = getattr(database, "db_path", None)
    job_store = JobStore(db_path) if db_path else JobStore()
    job_id, created = job_store.enqueue_remote(f"aws:{update_id}")
    if not created:
        existing_job = job_store.get_job(job_id) or {}
        existing_status = str(existing_job.get("status") or "pending")
        return {
            "running": existing_status in {"pending", "running"},
            "status": "queued" if existing_status in {"pending", "running"} else "success",
            "duplicate": True,
            "job_id": job_id,
            "last_message": "Esta solicitação já foi registrada.",
        }

    region_name = (os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "").strip() or None
    started = time.perf_counter()
    database.set_state(state_key, "queued")
    database.set_state("telegram_pipeline_active", f"queued:{update_id}")
    database.set_state("telegram_pipeline_active_at", str(int(time.time())))
    database.set_state("telegram_pipeline_last_error", "")
    try:
        client = boto3.client("lambda", region_name=region_name) if region_name else boto3.client("lambda")
        response = client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps({"newpostdin_worker": "run_pipeline", "update_id": update_id}).encode("utf-8"),
        )
        status_code = int(response.get("StatusCode", 0))
        duration_ms = int((time.perf_counter() - started) * 1000)
        if status_code != 202:
            raise _PipelineEnqueueError(
                f"Lambda recusou a tarefa do pipeline (HTTP {status_code})."
            )
        _listener_logger.info(
            "Pipeline enfileirado na Lambda (function=%s, region=%s, update_id=%s, job_id=%s, status=%d, duration_ms=%d).",
            function_name,
            region_name or "default",
            update_id,
            job_id,
            status_code,
            duration_ms,
        )
    except Exception as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        if isinstance(exc, _PipelineEnqueueError):
            detail = sanitize_log_message(str(exc))[:300]
        else:
            err_code = ""
            response_meta = getattr(exc, "response", None)
            if isinstance(response_meta, dict):
                err_code = str((response_meta.get("Error") or {}).get("Code") or "")
            detail_parts = [exc.__class__.__name__]
            if err_code:
                detail_parts.append(err_code)
            detail = sanitize_log_message(f"{'/'.join(detail_parts)}: {exc}")[:300]
        job_store.finish(job_id, success=False, message=detail, allow_pending=True)
        database.set_state(state_key, "failed")
        database.set_state("telegram_pipeline_active", "failed")
        database.set_state("telegram_pipeline_last_error", detail)
        _listener_logger.error(
            "Falha em lambda:InvokeFunction (function=%s, region=%s, update_id=%s, job_id=%s, duration_ms=%d): %s",
            function_name,
            region_name or "default",
            update_id,
            job_id,
            duration_ms,
            detail,
        )
        raise _PipelineEnqueueError(f"Não foi possível enfileirar a execução na AWS: {detail}") from exc
    return {
        "running": True,
        "status": "queued",
        "update_id": update_id,
        "job_id": job_id,
        "last_message": "Execução enfileirada na AWS. O Telegram receberá o rascunho quando o processamento terminar.",
        "poll_logs": False,
    }


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> str:
    message = request.query_params.get("message", "")
    return _render_login_page(message, mfa_required=_login_mfa_ui_enabled())


def _render_login_page(message: str = "", *, mfa_required: bool | None = None) -> str:
    safe_message = (message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    message_html = f'<p class="auth-message" role="alert">{safe_message}</p>' if safe_message else ""
    if mfa_required is None:
        mfa_required = _login_mfa_ui_enabled()
    mfa_help = (
        '<p class="field-help">Com o MFA habilitado, após a senha o código será enviado ao chat privado do bot Telegram configurado para esta instalação.</p>'
        if mfa_required
        else '<p class="field-help">A entrada usa e-mail ou telefone e senha. A verificação em duas etapas está desativada.</p>'
    )
    return _with_password_toggle_assets(f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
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
      <p class="card-intro">Use seu e-mail ou telefone e sua senha.</p>
      {message_html}
      <form method="post" action="/login">
        <label for="username">E-mail ou telefone</label>
        <input id="username" name="username" type="text" autocomplete="username" required>
        <label for="password">Senha</label>
        <input id="password" name="password" type="password" autocomplete="current-password" required>
        {mfa_help}
        <button class="primary-button" type="submit">Entrar</button>
      </form>
      <a class="secondary-button" href="/password/recover">Recuperar senha</a>
      <p class="auth-footnote">Sua sessão é protegida e validada pelo backend.</p>
    </section>
  </main>
</body>
</html>""")


def _with_password_toggle_assets(html: str) -> str:
    """Render password fields with an accessible toggle and shared behavior."""
    html = re.sub(
        r'(<input\b[^>]*\btype="password"[^>]*>)',
        lambda match: (
            '<span class="password-field">'
            + match.group(1)
            + '<button class="password-toggle" type="button" data-password-toggle '
            'aria-label="Mostrar senha" aria-pressed="false">'
            '<svg class="password-eye" viewBox="0 0 24 24" aria-hidden="true">'
            '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>'
            '</svg><svg class="password-eye-off" viewBox="0 0 24 24" aria-hidden="true">'
            '<path d="m3 3 18 18M10.6 5.2A10.8 10.8 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3 3.8M6.2 6.2C3.5 8.1 2 12 2 12s3.6 7 10 7a10 10 0 0 0 3-.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>'
            '</svg></button></span>'
        ),
        html,
        flags=re.IGNORECASE,
    )
    html = html.replace(
        '<link rel="stylesheet" href="/static/auth.css">',
        '<link rel="stylesheet" href="/static/auth.css">'
        '<link rel="stylesheet" href="/static/password-toggle.css">',
    )
    html = html.replace('</body>', '<script defer src="/static/password-toggle.js"></script></body>')
    return html


@app.post("/login")
async def login(request: Request) -> Any:
    owner = _auth_owner()
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    supplied_user = (form.get("username") or [""])[0].strip().lower()
    supplied_password = (form.get("password") or [""])[0]
    secret = (os.getenv("APP_SESSION_SECRET") or "").strip()
    if not secret or len(secret) < 32:
        return HTMLResponse(_render_login_page("Autenticação não configurada corretamente."), status_code=503)

    if owner is None:
        if hmac.compare_digest(supplied_user, "admin") and hmac.compare_digest(supplied_password, "Admin"):
            nonce = secrets.token_urlsafe(24)
            response = RedirectResponse("/register", status_code=303)
            response.set_cookie(_BOOTSTRAP_COOKIE, f"{nonce}.{_challenge_signature('bootstrap', nonce)}", max_age=600, httponly=True, secure=True, samesite="strict", path="/")
            return response
        return HTMLResponse(_render_login_page("Primeiro acesso: entre com Admin / Admin para cadastrar a conta proprietária."), status_code=401)

    if supplied_user != owner["email"].lower() and _normalize_phone(supplied_user) != owner.get("phone", ""):
        return HTMLResponse(_render_login_page("E-mail ou senha inválidos."), status_code=401)
    if not hmac.compare_digest(_password_hash(supplied_password, owner["salt"]), owner["password_hash"]):
        return HTMLResponse(_render_login_page("E-mail ou senha inválidos."), status_code=401)

    if not _admin_mfa_required():
        response = RedirectResponse("/", status_code=303)
        _set_session_cookie(response, owner["email"])
        return response

    configuration_error = _mfa_configuration_error(owner)
    if configuration_error:
        return HTMLResponse(_render_login_page(configuration_error, mfa_required=True), status_code=503)

    nonce = secrets.token_urlsafe(24)
    code = _new_code()
    pending = {"digest": _code_digest(nonce, code), "created_at": int(time.time()), "attempts": 0, "purpose": "login"}
    _auth_database().set_state(f"auth.challenge.{nonce}", json.dumps(pending))
    try:
        await asyncio.to_thread(_send_auth_code, code, "entrar")
    except Exception:
        _auth_database().set_state(f"auth.challenge.{nonce}", "")
        return HTMLResponse(
            _render_login_page(
                "O MFA está habilitado, mas não foi possível acessar o chat privado do bot Telegram configurado para esta instalação. Confira a configuração e a disponibilidade do bot antes de tentar novamente.",
                mfa_required=True,
            ),
            status_code=503,
        )
    response = RedirectResponse("/login/verify", status_code=303)
    response.set_cookie(_CHALLENGE_COOKIE, f"{nonce}.{_challenge_signature('login', nonce)}", max_age=_AUTH_CODE_TTL_SECONDS, httponly=True, secure=True, samesite="strict", path="/")
    return response


@app.get("/password/recover", response_class=HTMLResponse)
async def password_recovery_page(request: Request) -> Any:
    if _auth_owner() is None:
        return RedirectResponse(
            "/login?message=Conclua+o+cadastro+inicial+antes+de+recuperar+a+senha.",
            status_code=303,
        )
    return _render_recovery_page(request.query_params.get("message", ""))


@app.post("/password/recover")
async def password_recovery(request: Request) -> Any:
    owner = _auth_owner()
    if owner is None:
        return RedirectResponse(
            "/login?message=Conclua+o+cadastro+inicial+antes+de+recuperar+a+senha.",
            status_code=303,
        )

    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    identifier = (form.get("username") or [""])[0].strip()
    normalized = identifier.lower()
    owner_match = normalized == owner["email"].lower() or _normalize_phone(identifier) == owner.get("phone", "")
    nonce = secrets.token_urlsafe(24)
    code = _new_code()
    now = int(time.time())
    last_requested = _auth_database().get_state(_PASSWORD_RESET_COOLDOWN_KEY)
    can_send = owner_match and (not last_requested or now - int(last_requested) >= _PASSWORD_RESET_COOLDOWN_SECONDS)
    pending = {
        "digest": _code_digest(nonce, code if can_send else _new_code()),
        "created_at": now,
        "attempts": 0,
        "purpose": "password_reset",
        "owner_match": can_send,
    }
    _auth_database().set_state(f"auth.challenge.{nonce}", json.dumps(pending))
    if can_send:
        _auth_database().set_state(_PASSWORD_RESET_COOLDOWN_KEY, str(now))
        try:
            await asyncio.to_thread(_send_auth_code, code, "recuperar a senha")
        except Exception:
            pending["owner_match"] = False
            pending["digest"] = _code_digest(nonce, _new_code())
            _auth_database().set_state(f"auth.challenge.{nonce}", json.dumps(pending))

    response = RedirectResponse("/password/recover/verify", status_code=303)
    response.set_cookie(
        _CHALLENGE_COOKIE,
        f"{nonce}.{_challenge_signature('password_reset', nonce)}",
        max_age=_AUTH_CODE_TTL_SECONDS,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


@app.get("/password/recover/verify", response_class=HTMLResponse)
async def password_recovery_verify_page(request: Request) -> Any:
    nonce = _valid_challenge_cookie(request, "password_reset", _CHALLENGE_COOKIE)
    pending = _auth_database().get_state(f"auth.challenge.{nonce}") if nonce else ""
    if nonce is None or not pending:
        return RedirectResponse("/password/recover", status_code=303)
    return _render_password_reset_page()


@app.post("/password/recover/verify")
async def password_recovery_verify(request: Request) -> Any:
    nonce = _valid_challenge_cookie(request, "password_reset", _CHALLENGE_COOKIE)
    raw = _auth_database().get_state(f"auth.challenge.{nonce}") if nonce else ""
    if nonce is None or not raw:
        return RedirectResponse("/password/recover", status_code=303)

    pending = json.loads(raw)
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    code = (form.get("code") or [""])[0].strip().upper()
    password = (form.get("password") or [""])[0]
    repeated = (form.get("password_confirm") or [""])[0]
    if not _password_valid(password):
        return HTMLResponse(
            _render_password_reset_page("A senha precisa ter 8 caracteres, maiúscula, minúscula, número e um especial (!@#$)."),
            status_code=400,
        )
    if not hmac.compare_digest(password, repeated):
        return HTMLResponse(_render_password_reset_page("As senhas não coincidem."), status_code=400)
    if int(time.time()) - int(pending["created_at"]) > _AUTH_CODE_TTL_SECONDS or int(pending["attempts"]) >= 5:
        _auth_database().set_state(f"auth.challenge.{nonce}", "")
        response = RedirectResponse("/password/recover?message=O+c%C3%B3digo+expirou.+Recomece+a+recupera%C3%A7%C3%A3o.", status_code=303)
        response.delete_cookie(_CHALLENGE_COOKIE, path="/")
        return response
    if not hmac.compare_digest(_code_digest(nonce, code), pending["digest"]) or not pending.get("owner_match"):
        pending["attempts"] += 1
        _auth_database().set_state(f"auth.challenge.{nonce}", json.dumps(pending))
        return HTMLResponse(
            _render_password_reset_page("Código inválido. Confira a mensagem do bot no Telegram."),
            status_code=401,
        )

    owner = _auth_owner()
    if owner is None:
        _auth_database().set_state(f"auth.challenge.{nonce}", "")
        return RedirectResponse("/login", status_code=303)
    salt = secrets.token_hex(16)
    owner["salt"] = salt
    owner["password_hash"] = _password_hash(password, salt)
    owner["password_changed_at"] = int(time.time()) + 1
    _auth_database().set_state(_AUTH_OWNER_KEY, json.dumps(owner))
    _auth_database().set_state(f"auth.challenge.{nonce}", "")
    response = RedirectResponse(
        "/login?message=Senha+atualizada.+Entre+com+a+nova+senha.",
        status_code=303,
    )
    response.delete_cookie(_CHALLENGE_COOKIE, path="/")
    return response


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request) -> Any:
    nonce = _valid_challenge_cookie(request, "bootstrap", _BOOTSTRAP_COOKIE)
    if _auth_owner() is not None or nonce is None:
        return RedirectResponse("/login?message=O+cadastro+s%C3%B3+fica+dispon%C3%ADvel+no+primeiro+acesso.", status_code=303)
    return _render_register_page()


@app.post("/register")
async def register(request: Request) -> Any:
    nonce = _valid_challenge_cookie(request, "bootstrap", _BOOTSTRAP_COOKIE)
    if _auth_owner() is not None or nonce is None:
        raise HTTPException(status_code=403, detail="Cadastro inicial não autorizado.")
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    email = (form.get("email") or [""])[0].strip().lower()
    phone = _normalize_phone((form.get("phone") or [""])[0].strip())
    password = (form.get("password") or [""])[0]
    repeated = (form.get("password_confirm") or [""])[0]
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        return HTMLResponse(_render_register_page("Informe um e-mail válido."), status_code=400)
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        return HTMLResponse(_render_register_page("Informe o telefone no formato internacional, por exemplo +5511999999999."), status_code=400)
    if not _password_valid(password):
        return HTMLResponse(_render_register_page("A senha precisa ter 8 caracteres, maiúscula, minúscula, número e um especial (!@#$)."), status_code=400)
    if not hmac.compare_digest(password, repeated):
        return HTMLResponse(_render_register_page("As senhas não coincidem."), status_code=400)

    salt = secrets.token_hex(16)
    owner = {
        "email": email,
        "phone": phone,
        "salt": salt,
        "password_hash": _password_hash(password, salt),
        "password_changed_at": str(int(time.time())),
    }
    _auth_database().set_state(_AUTH_OWNER_KEY, json.dumps(owner))
    response = RedirectResponse("/", status_code=303)
    _set_session_cookie(response, owner["email"])
    return response


@app.get("/register/verify", response_class=HTMLResponse)
async def register_verify_page(request: Request) -> Any:
    if _valid_challenge_cookie(request, "enrollment", _CHALLENGE_COOKIE) is None:
        return RedirectResponse("/login", status_code=303)
    return _render_code_page("Confirmar cadastro", "Digite o código enviado pelo bot privado no Telegram.", "/register/verify")


@app.post("/register/verify")
async def register_verify(request: Request) -> Any:
    challenge = _valid_challenge_cookie(request, "enrollment", _CHALLENGE_COOKIE)
    pending = _auth_database().get_state(_AUTH_PENDING_ENROLLMENT_KEY)
    if challenge is None or not pending or _auth_owner() is not None:
        raise HTTPException(status_code=403, detail="Cadastro expirado ou não autorizado.")
    data = json.loads(pending)
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    code = (form.get("code") or [""])[0].strip()
    if int(time.time()) - int(data["created_at"]) > _AUTH_CODE_TTL_SECONDS or int(data["attempts"]) >= 5:
        _auth_database().set_state(_AUTH_PENDING_ENROLLMENT_KEY, "")
        return HTMLResponse(_render_register_page("Código expirado. Recomece o cadastro pelo login."), status_code=410)
    if not hmac.compare_digest(_code_digest(challenge, code), data["digest"]):
        data["attempts"] += 1
        _auth_database().set_state(_AUTH_PENDING_ENROLLMENT_KEY, json.dumps(data))
        return HTMLResponse(_render_code_page("Confirmar cadastro", "Código inválido. Confira a mensagem do bot no Telegram.", "/register/verify", error=True), status_code=401)
    owner = {key: data[key] for key in ("email", "phone", "salt", "password_hash")}
    _auth_database().set_state(_AUTH_OWNER_KEY, json.dumps(owner))
    _auth_database().set_state(_AUTH_PENDING_ENROLLMENT_KEY, "")
    response = RedirectResponse("/", status_code=303)
    _set_session_cookie(response, owner["email"])
    response.delete_cookie(_BOOTSTRAP_COOKIE, path="/")
    response.delete_cookie(_CHALLENGE_COOKIE, path="/")
    return response


@app.get("/login/verify", response_class=HTMLResponse)
async def login_verify_page(request: Request) -> Any:
    if _valid_challenge_cookie(request, "login", _CHALLENGE_COOKIE) is None:
        return RedirectResponse("/login", status_code=303)
    return _render_code_page(
        "Verificação em duas etapas",
        "O código foi enviado ao chat privado do bot Telegram configurado para esta instalação. Digite-o para concluir o login.",
        "/login/verify",
    )


@app.post("/login/verify")
async def login_verify(request: Request) -> Any:
    nonce = _valid_challenge_cookie(request, "login", _CHALLENGE_COOKIE)
    raw = _auth_database().get_state(f"auth.challenge.{nonce}") if nonce else ""
    if nonce is None or not raw:
        return RedirectResponse("/login", status_code=303)
    pending = json.loads(raw)
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    code = (form.get("code") or [""])[0].strip()
    if int(time.time()) - int(pending["created_at"]) > _AUTH_CODE_TTL_SECONDS or int(pending["attempts"]) >= 5:
        _auth_database().set_state(f"auth.challenge.{nonce}", "")
        return RedirectResponse("/login?message=O+c%C3%B3digo+expirou.+Entre+novamente.", status_code=303)
    if not hmac.compare_digest(_code_digest(nonce, code), pending["digest"]):
        pending["attempts"] += 1
        _auth_database().set_state(f"auth.challenge.{nonce}", json.dumps(pending))
        return HTMLResponse(_render_code_page("Verificação em duas etapas", "Código inválido. Confira a mensagem do bot no Telegram.", "/login/verify", error=True), status_code=401)
    _auth_database().set_state(f"auth.challenge.{nonce}", "")
    response = RedirectResponse("/", status_code=303)
    owner = _auth_owner()
    if owner is None:
        return RedirectResponse("/login", status_code=303)
    _set_session_cookie(response, owner["email"])
    response.delete_cookie(_CHALLENGE_COOKIE, path="/")
    return response


def _set_session_cookie(response: Any, username: str) -> None:
    timestamp = int(time.time())
    payload_user = base64.urlsafe_b64encode(username.encode("utf-8")).decode("ascii").rstrip("=")
    payload = f"{timestamp}.{payload_user}".encode("utf-8")
    signature = hmac.new((os.getenv("APP_SESSION_SECRET") or "").strip().encode("utf-8"), payload, hashlib.sha256).hexdigest()
    response.set_cookie(_SESSION_COOKIE, f"{timestamp}.{payload_user}.{signature}", max_age=_SESSION_TTL_SECONDS, httponly=True, secure=True, samesite="strict", path="/")


def _render_register_page(message: str = "") -> str:
    alert = f'<p class="auth-message" role="alert">{message}</p>' if message else ""
    return _with_password_toggle_assets(f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0f172a"><link rel="icon" href="/static/logo.jpg"><link rel="stylesheet" href="/static/auth.css"><title>Cadastrar — NewPostDin</title></head><body><header class="site-header"><a class="brand" href="/" aria-label="NewPostDin"><img class="brand-logo" src="/static/logo.jpg" alt=""><span><strong>NewPostDin</strong><small>Curadoria RSS, redação com Gemini e revisão via Telegram</small></span></a><span class="secure-pill"><i></i>Cadastro inicial</span></header><main class="auth-layout"><section class="auth-intro"><p class="eyebrow">PRIMEIRO ACESSO</p><h1>Cadastre a conta proprietária</h1><p>Este é um cadastro único do administrador. Nenhum código MFA é enviado durante o cadastro.</p><div class="brand-banner"><img src="/static/logo.jpg" alt="NewPostDin"></div></section><section class="auth-card"><h2>Criar conta</h2><p class="card-intro">Este cadastro único substitui as credenciais iniciais Admin/Admin.</p>{alert}<form method="post" action="/register"><label for="email">E-mail</label><input id="email" name="email" type="email" autocomplete="email" required><label for="phone">Telefone (com código do país)</label><input id="phone" name="phone" type="tel" autocomplete="tel" placeholder="+5511999999999" pattern="\\+[1-9][0-9]{{7,14}}" required><label for="password">Senha</label><input id="password" name="password" type="password" autocomplete="new-password" minlength="8" required><p class="field-help">Mínimo de 8 caracteres, com maiúscula, minúscula, número e um destes caracteres: ! @ # $.</p><label for="password-confirm">Confirme a senha</label><input id="password-confirm" name="password_confirm" type="password" autocomplete="new-password" minlength="8" required><button class="primary-button" type="submit">Criar conta e entrar</button></form><p class="auth-footnote">Somente uma conta proprietária pode ser cadastrada.</p></section></main></body></html>""")


def _render_recovery_page(message: str = "") -> str:
    safe_message = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    alert = f'<p class="auth-message" role="alert">{safe_message}</p>' if safe_message else ""
    return f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0f172a"><link rel="icon" href="/static/logo.jpg"><link rel="stylesheet" href="/static/auth.css"><title>Recuperar senha — NewPostDin</title></head><body><header class="site-header"><a class="brand" href="/" aria-label="NewPostDin"><img class="brand-logo" src="/static/logo.jpg" alt=""><span><strong>NewPostDin</strong><small>Curadoria RSS, redação com Gemini e revisão via Telegram</small></span></a><span class="secure-pill"><i></i>Verificação por Telegram</span></header><main class="auth-layout"><section class="auth-intro"><p class="eyebrow">RECUPERAÇÃO DE ACESSO</p><h1>Recupere sua senha</h1><p>Informe o e-mail ou telefone da conta proprietária. Enviaremos um código ao chat privado do bot NewPostDin no Telegram.</p><div class="brand-banner"><img src="/static/logo.jpg" alt="NewPostDin"></div></section><section class="auth-card"><h2>Recuperar senha</h2><p class="card-intro">A conta será localizada pelo e-mail ou telefone cadastrado.</p>{alert}<form method="post" action="/password/recover"><label for="username">E-mail ou telefone</label><input id="username" name="username" type="text" autocomplete="username" required><button class="primary-button" type="submit">Enviar código pelo Telegram</button></form><a class="secondary-button" href="/login">Voltar para entrar</a></section></main></body></html>"""


def _render_password_reset_page(message: str = "") -> str:
    safe_message = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    alert = f'<p class="auth-message" role="alert">{safe_message}</p>' if safe_message else ""
    return _with_password_toggle_assets(f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0f172a"><link rel="icon" href="/static/logo.jpg"><link rel="stylesheet" href="/static/auth.css"><title>Definir nova senha — NewPostDin</title></head><body><header class="site-header"><a class="brand" href="/" aria-label="NewPostDin"><img class="brand-logo" src="/static/logo.jpg" alt=""><span><strong>NewPostDin</strong><small>Curadoria RSS, redação com Gemini e revisão via Telegram</small></span></a><span class="secure-pill"><i></i>Verificação por Telegram</span></header><main class="auth-layout"><section class="auth-intro"><p class="eyebrow">SEGURANÇA</p><h1>Defina uma nova senha</h1><p>Use o código enviado pelo bot privado NewPostDin no Telegram e escolha uma senha segura.</p><div class="brand-banner"><img src="/static/logo.jpg" alt="NewPostDin"></div></section><section class="auth-card"><h2>Nova senha</h2>{alert}<form method="post" action="/password/recover/verify"><label for="code">Código de 6 letras e números</label><input id="code" name="code" type="text" inputmode="text" pattern="[A-Za-z0-9]{{6}}" autocomplete="one-time-code" autocapitalize="characters" maxlength="6" required><label for="password">Nova senha</label><input id="password" name="password" type="password" autocomplete="new-password" minlength="8" required><p class="field-help">Mínimo de 8 caracteres, com maiúscula, minúscula, número e um destes caracteres: ! @ # $.</p><label for="password-confirm">Confirme a nova senha</label><input id="password-confirm" name="password_confirm" type="password" autocomplete="new-password" minlength="8" required><button class="primary-button" type="submit">Salvar nova senha</button></form></section></main></body></html>""")


def _render_code_page(title: str, description: str, action: str, error: bool = False) -> str:
    alert = f'<p class="auth-message" role="alert">{description}</p>' if error else ""
    help_text = "" if error else f"<p class=\"card-intro\">{description}</p>"
    return f"""<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0f172a"><link rel="icon" href="/static/logo.jpg"><link rel="stylesheet" href="/static/auth.css"><title>{title} — NewPostDin</title></head><body><header class="site-header"><a class="brand" href="/" aria-label="NewPostDin"><img class="brand-logo" src="/static/logo.jpg" alt=""><span><strong>NewPostDin</strong><small>Curadoria RSS, redação com Gemini e revisão via Telegram</small></span></a><span class="secure-pill"><i></i>Verificação por Telegram</span></header><main class="auth-layout"><section class="auth-intro"><p class="eyebrow">SEGURANÇA</p><h1>{title}</h1><p>Digite o código de uso único enviado pelo bot NewPostDin no Telegram.</p><div class="brand-banner"><img src="/static/logo.jpg" alt="NewPostDin"></div></section><section class="auth-card"><h2>{title}</h2>{alert}{help_text}<form method="post" action="{action}"><label for="code">Código de 6 letras e números</label><input id="code" name="code" type="text" inputmode="text" pattern="[A-Za-z0-9]{{6}}" autocomplete="one-time-code" autocapitalize="characters" maxlength="6" required><button class="primary-button" type="submit">Confirmar código</button></form></section></main></body></html>"""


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
            try:
                pipeline = await asyncio.to_thread(_enqueue_telegram_pipeline, int(update["update_id"]))
            except Exception as exc:
                _listener_logger.error("Falha ao enfileirar pedido Telegram (%s).", exc.__class__.__name__)
                pipeline = {"running": False, "status": "failed"}
                receipt = "Não consegui iniciar a execução agora. Tente novamente mais tarde."
            else:
                if pipeline.get("duplicate"):
                    receipt = "Esta solicitação já foi registrada."
                elif pipeline.get("status") == "busy":
                    receipt = "Já existe uma execução em andamento. Tente novamente quando ela terminar."
                else:
                    receipt = "Solicitação recebida. O Modo Real foi enfileirado em segundo plano."
            result["pipeline"] = pipeline
            try:
                await asyncio.to_thread(send_telegram_message, receipt)
            except Exception as exc:
                _listener_logger.error("Falha ao enviar recibo Telegram (%s).", exc.__class__.__name__)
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
    {
        f"{HOST}:{PORT}",
        HOST,
        f"127.0.0.1:{PORT}",
        "127.0.0.1",
        f"localhost:{PORT}",
        "localhost",
        "testserver",
    }
)
_ALLOWED_ORIGINS = frozenset(
    {
        f"http://{HOST}:{PORT}",
        f"http://127.0.0.1:{PORT}",
        f"http://localhost:{PORT}",
        "http://testserver",
    }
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
    public_auth_paths = {
        "/login",
        "/login/verify",
        "/register",
        "/register/verify",
        "/password/recover",
        "/password/recover/verify",
        "/telegram/webhook",
        "/api/x/oauth/callback",
    }
    if _admin_auth_required() and request.url.path not in public_auth_paths and not request.url.path.startswith("/static/"):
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
            is_auth_form = request.url.path in {
                "/login",
                "/login/verify",
                "/register",
                "/register/verify",
                "/password/recover",
                "/password/recover/verify",
            } and "application/x-www-form-urlencoded" in ctype
            if "application/json" not in ctype and not is_auth_form:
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


class SocialNetworkPauseRequest(BaseModel):
    paused: bool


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


def _pipeline_status() -> dict[str, Any]:
    status = pipeline_manager.get_state()
    database = Database()
    persisted = database.get_state("telegram_pipeline_active").strip()
    if persisted.startswith(("queued:", "running:")):
        if _is_active_pipeline_stale(database):
            return {
                "running": False,
                "status": "error",
                "last_message": "A execução anterior na AWS expirou sem confirmar término. Você pode tentar novamente.",
                "poll_logs": False,
            }
        is_queued = persisted.startswith("queued:")
        return {
            "running": True,
            "status": "queued" if is_queued else "running",
            "last_message": (
                "Execução enfileirada na AWS. Aguardando processamento em segundo plano."
                if is_queued
                else "Execução em andamento na AWS."
            ),
            "poll_logs": False,
        }
    if persisted == "completed":
        return {"running": False, "status": "success", "last_message": "Execução concluída na AWS."}
    if persisted == "failed":
        last_error = sanitize_log_message(database.get_state("telegram_pipeline_last_error").strip())
        msg = (
            f"A última execução na AWS falhou: {last_error}"
            if last_error
            else "A última execução na AWS falhou."
        )
        return {"running": False, "status": "error", "last_message": msg}
    return status


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    db = Database()
    env_data = get_env_overview()
    configured_map = {f["key"]: f["configured"] for f in env_data["fields"]}
    return {
        "pipeline": _pipeline_status(),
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
        "pipeline": _pipeline_status(),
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
    except _PipelineEnqueueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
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


@app.get("/api/social-networks")
def get_social_networks() -> dict[str, dict[str, bool]]:
    return get_social_network_states()


@app.post("/api/social-networks/{network}/pause")
def update_social_network_pause(network: str, req: SocialNetworkPauseRequest) -> dict[str, bool]:
    try:
        return set_social_network_paused(network, req.paused)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
    except DuplicateFeedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/feeds")
def add_feed(feed: FeedEntry) -> dict[str, Any]:
    try:
        current = list_feeds()
        saved = save_feeds([*current, feed])
        return {"ok": True, "feeds": [f.model_dump() for f in saved]}
    except DuplicateFeedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
