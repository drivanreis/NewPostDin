"""Servidor FastAPI local do NewPostDin vinculado estritamente a 127.0.0.1:8000."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import sys
import threading
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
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
from src.review.telegram_bot import poll_telegram_updates_once, reconcile_telegram_messages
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
    try:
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
    if os.getenv("NEWPOSTDIN_DISABLE_LISTENER", "0") != "1":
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


@app.middleware("http")
async def _local_security_middleware(request: Request, call_next: Any) -> Any:
    """Bloqueia DNS rebinding, CSRF cross-origin e injeta headers defensivos."""
    host_header = (request.headers.get("host") or "").strip().lower()
    if host_header and host_header not in _ALLOWED_HOSTS:
        return JSONResponse(status_code=403, content={"detail": "Host não autorizado."})

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        sec_fetch = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch and sec_fetch not in ("same-origin", "none"):
            return JSONResponse(status_code=403, content={"detail": "Requisição cross-site bloqueada."})

        origin = (request.headers.get("origin") or "").strip().lower()
        if origin and origin not in _ALLOWED_ORIGINS:
            return JSONResponse(status_code=403, content={"detail": "Origem não autorizada."})

        referer = (request.headers.get("referer") or "").strip()
        if referer:
            parsed_ref = urlparse(referer)
            ref_origin = f"{parsed_ref.scheme.lower()}://{parsed_ref.netloc.lower()}"
            if ref_origin not in _ALLOWED_ORIGINS:
                return JSONResponse(status_code=403, content={"detail": "Referer não autorizado."})

        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > 0:
            ctype = (request.headers.get("content-type") or "").lower()
            if "application/json" not in ctype:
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
        state = pipeline_manager.start_real()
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
