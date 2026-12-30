"""Bot de revisão no Telegram via long polling (`getUpdates`, sem webhook)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

from src.agent.healthcheck import install_secret_log_filter
from src.db.database import Database
from src.publish.base import PublishResult, PublisherError
from src.publish.bluesky_client import BlueskyPublisher
from src.publish.linkedin_client import LinkedInError, LinkedInPublisher, publish_post
from src.publish.x_client import XPublisher

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATE_ROOT = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or PROJECT_ROOT)
DEFAULT_OUTPUT_DIR = STATE_ROOT / "output"
TELEGRAM_API_BASE = "https://api.telegram.org"
POLL_TIMEOUT_S = 30
TELEGRAM_MAX_TEXT = 4096

_HEADER_RE = re.compile(r"\A#[^\n]*\n[\s\S]*?\n---\s*\n+")


def _safe_viral_score(value: object) -> float | None:
    """Return a finite score or None for absent, malformed or non-finite values."""
    if value is None:
        return None
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return score if math.isfinite(score) else None


def _row_viral_score(row: dict[str, Any] | None) -> float | None:
    """Return a valid persisted score, treating absent/legacy values as unknown."""
    return _safe_viral_score(row.get("viral_score")) if row else None


class TelegramReviewError(RuntimeError):
    """Erro na comunicação ou configuração do bot do Telegram."""


def _load_telegram_config() -> tuple[str, str]:
    load_dotenv(dotenv_path=STATE_ROOT / ".env", override=False)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise TelegramReviewError(
            "TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID devem estar definidos no .env ou ambiente."
        )
    return token, chat_id


def send_telegram_auth_code(code: str, purpose: str) -> None:
    """Deliver a short-lived owner authentication code to the configured private chat."""
    token, chat_id = _load_telegram_config()
    text = (
        f"Código de segurança NewPostDin ({purpose}): {code}\n"
        "Expira em 10 minutos. Não compartilhe este código."
    )
    with httpx.Client() as client:
        _tg_call(client, token, "sendMessage", {"chat_id": chat_id, "text": text})


def extract_post_body(md_path: Path) -> str:
    """Remove o cabeçalho de metadados (`# Título ... ---`) e retorna apenas o texto do post."""
    raw = md_path.read_text(encoding="utf-8")
    body = _HEADER_RE.sub("", raw, count=1).strip()
    if body:
        return body
    if "\n---\n" in raw:
        return raw.split("\n---\n", 1)[1].strip()
    return raw.strip()


def _tg_call(
    client: httpx.Client,
    token: str,
    method: str,
    payload: dict[str, Any],
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    url = f"{TELEGRAM_API_BASE}/bot{token}/{method}"
    try:
        resp = client.post(url, json=payload, timeout=timeout_s)
    except httpx.HTTPError as exc:
        raise TelegramReviewError(f"Erro de rede ao chamar Telegram ({method}): {exc}") from exc

    if resp.status_code != 200:
        raise TelegramReviewError(
            f"Telegram ({method}) respondeu HTTP {resp.status_code}: {resp.text[:300]}"
        )
    data = resp.json()
    if not data.get("ok"):
        raise TelegramReviewError(
            f"Telegram ({method}) retornou erro: {data.get('description', 'desconhecido')}"
        )
    return data


def short_file_id(filename: str) -> str:
    """Gera identificador curto fixo (16 chars hex SHA-256) para caber no callback_data."""
    return hashlib.sha256(filename.encode("utf-8")).hexdigest()[:16]


def _resolve_file_by_short_id(output_dir: Path, short_id: str) -> Path | None:
    """Resolve um id curto de volta para o arquivo `.md` correspondente em `output/`."""
    if not output_dir.exists() or not re.fullmatch(r"[0-9a-f]{16}", short_id):
        return None
    for md_path in output_dir.glob("*.md"):
        if md_path.is_file() and short_file_id(md_path.name) == short_id:
            return md_path
    return None


def _send_for_review(
    client: httpx.Client,
    token: str,
    chat_id: str,
    md_path: Path,
    viral_score: float | None = None,
    viral_signals_json: str = "{}",
) -> int:
    body = extract_post_body(md_path)
    filename = md_path.name
    file_id = short_file_id(filename)
    approve_all_cb = f"approve_all:{file_id}"
    approve_linkedin_cb = f"approve_linkedin:{file_id}"
    approve_bluesky_cb = f"approve_bluesky:{file_id}"
    approve_x_cb = f"approve_x:{file_id}"
    defer_cb = f"defer:{file_id}"
    reject_cb = f"reject:{file_id}"

    score_line = ""
    viral_score = _safe_viral_score(viral_score)
    if viral_score is not None:
        score_line = f"📊 Relevância: {max(0.0, min(100.0, viral_score)):.1f}/100"
        try:
            signals = json.loads(viral_signals_json or "{}")
        except (TypeError, ValueError):
            signals = {}
        if not isinstance(signals, dict):
            signals = {}
        if signals.get("hn_item_id"):
            try:
                points = max(0, int(signals.get("hn_score", 0) or 0))
            except (TypeError, ValueError, OverflowError):
                points = 0
            try:
                comments = max(0, int(signals.get("hn_comments", 0) or 0))
            except (TypeError, ValueError, OverflowError):
                comments = 0
            score_line += f" • HN {points} pontos, {comments} comentários"
        score_line += "\n\n"
    text = f"{score_line}{body}"[:TELEGRAM_MAX_TEXT]
    payload = {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✅ Aprovar Tudo", "callback_data": approve_all_cb},
                    {"text": "💼 Só LinkedIn", "callback_data": approve_linkedin_cb},
                ],
                [
                    {"text": "🦋 Só Bluesky", "callback_data": approve_bluesky_cb},
                    {"text": "𝕏 Só X", "callback_data": approve_x_cb},
                ],
                [
                    {"text": "⏳ Decidir depois", "callback_data": defer_cb},
                ],
                [
                    {"text": "❌ Reprovar e Excluir", "callback_data": reject_cb},
                ],
            ]
        },
    }
    res = _tg_call(client, token, "sendMessage", payload)
    message_id = int(res["result"]["message_id"])
    logger.info("Enviado para revisão no Telegram (%s, id=%s, msg_id=%d).", filename, file_id, message_id)
    return message_id


def _edit_message(
    client: httpx.Client,
    token: str,
    chat_id: str,
    message_id: int,
    new_text: str,
) -> None:
    _tg_call(
        client,
        token,
        "editMessageText",
        {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": new_text[:TELEGRAM_MAX_TEXT],
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": []},
        },
    )


def _clear_reply_markup(
    client: httpx.Client,
    token: str,
    chat_id: str,
    message_id: int,
) -> None:
    try:
        _tg_call(
            client,
            token,
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
            },
        )
    except TelegramReviewError as exc:
        if "message is not modified" not in str(exc).lower():
            raise


def _answer_callback(
    client: httpx.Client,
    token: str,
    callback_id: str,
    text: str = "",
    show_alert: bool = False,
) -> None:
    payload: dict[str, Any] = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text[:200]
        payload["show_alert"] = show_alert
    _tg_call(client, token, "answerCallbackQuery", payload)


def _publish_to_channel(platform: str, body: str, short_social: str = "") -> PublishResult:
    """Select a publisher adapter without exposing credentials to the caller."""
    if platform == "linkedin":
        return LinkedInPublisher(publish_fn=publish_post).publish(body)
    if platform == "bluesky":
        return BlueskyPublisher().publish(short_social or body)
    if platform == "x":
        return XPublisher().publish(short_social or body)
    raise PublisherError(platform, "Canal de publicação não suportado.")


def _handle_callback(
    client: httpx.Client,
    token: str,
    expected_chat_id: str,
    callback_query: dict[str, Any],
    output_dir: Path,
    db: Database,
    pending_files: set[str],
) -> None:
    callback_id = callback_query["id"]
    message = callback_query.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    message_id = message.get("message_id")
    data = (callback_query.get("data") or "").strip()

    if chat_id != str(expected_chat_id):
        _answer_callback(client, token, callback_id, "Chat não autorizado.", show_alert=True)
        return

    if ":" not in data:
        _answer_callback(client, token, callback_id, "Ação inválida.")
        return

    action, short_id = data.split(":", 1)
    if action not in (
        "approve", "approve_all", "approve_linkedin", "approve_bluesky", "approve_x", "defer", "reject"
    ) or not re.fullmatch(r"[0-9a-f]{16}", short_id):
        _answer_callback(client, token, callback_id, "Dados inválidos.")
        return

    target_path = _resolve_file_by_short_id(output_dir, short_id)
    already_processed = (
        target_path is None
        or not target_path.is_file()
        or db.is_output_already_processed(target_path.name)
    )
    if already_processed:
        _answer_callback(
            client,
            token,
            callback_id,
            "Este rascunho já foi processado ou removido.",
            show_alert=True,
        )
        if message_id is not None:
            try:
                _clear_reply_markup(client, token, chat_id, int(message_id))
            except TelegramReviewError as exc:
                logger.warning("Não foi possível limpar botões antigos (msg_id=%s): %s", message_id, exc)
        for name in list(pending_files):
            if short_file_id(name) == short_id:
                pending_files.discard(name)
        return

    filename = target_path.name
    body = extract_post_body(target_path)

    if action in ("approve", "approve_all", "approve_linkedin", "approve_bluesky", "approve_x"):
        post_record = db.get_post_by_filename(filename)
        if not post_record:
            _answer_callback(client, token, callback_id, "Registro do rascunho não encontrado.", show_alert=True)
            return
        targets = (
            ["linkedin", "bluesky", "x"]
            if action == "approve_all"
            else ["bluesky"]
            if action == "approve_bluesky"
            else ["x"]
            if action == "approve_x"
            else ["linkedin"]
        )
        try:
            prior_results = json.loads(str(post_record.get("publication_status_json") or "{}"))
        except (TypeError, ValueError):
            prior_results = {}
        if not isinstance(prior_results, dict):
            prior_results = {}

        failed: list[str] = []
        paused: list[str] = []
        for platform in targets:
            previous = prior_results.get(platform)
            if isinstance(previous, dict) and previous.get("status") == "published":
                continue
            if db.get_state(f"social_paused_{platform}", "false") == "true":
                paused.append(platform)
                db.update_post_publication_status(
                    int(post_record["id"]), platform, "paused", error="Publicação desativada nesta rede."
                )
                continue
            short_social = str(post_record.get("short_social") or "").strip()
            try:
                result = _publish_to_channel(platform, body, short_social)
            except (LinkedInError, PublisherError):
                failed.append(platform)
                db.update_post_publication_status(
                    int(post_record["id"]), platform, "failed", error="Falha na publicação; confira a conexão da rede."
                )
                logger.warning("Falha ao publicar rascunho %s na rede %s.", filename, platform)
            else:
                db.update_post_publication_status(
                    int(post_record["id"]), platform, "published", external_post_id=result.post_id
                )

        updated_record = db.get_post_by_filename(filename) or post_record
        try:
            saved_results = json.loads(str(updated_record.get("publication_status_json") or "{}"))
        except (TypeError, ValueError):
            saved_results = {}
        if not isinstance(saved_results, dict):
            saved_results = {}
        completed = all(
            isinstance(saved_results.get(platform), dict)
            and saved_results[platform].get("status") == "published"
            for platform in targets
        )
        if not completed:
            published_names = [
                name for name in targets
                if isinstance(saved_results.get(name), dict)
                and saved_results[name].get("status") == "published"
            ]
            receipt = "⚠️ Publicação parcial. "
            if paused:
                receipt += "Pausado: " + ", ".join(paused) + ". "
            if published_names:
                receipt += "Publicado: " + ", ".join(published_names) + ". "
            receipt += "Retome a rede e tente novamente." if paused else "Revise a conexão e tente novamente."
            _answer_callback(client, token, callback_id, receipt, show_alert=True)
            logger.warning("Publicação parcial do rascunho %s; o arquivo foi mantido para nova tentativa.", filename)
            return

        db.update_status_by_output_filename(filename, article_status="published", post_status="published")
        target_path.unlink(missing_ok=True)
        pending_files.discard(filename)
        if len(targets) == 1:
            platform = targets[0]
            post_id = str(saved_results[platform].get("post_id") or "")
            platform_label = {"linkedin": "LinkedIn", "bluesky": "Bluesky", "x": "X"}[platform]
            receipt = f"✅ Publicado no {platform_label} ({post_id}): {filename}"
        else:
            labels = {"linkedin": "LinkedIn", "bluesky": "Bluesky", "x": "X"}
            receipt = f"✅ Publicado em {', '.join(labels[name] for name in targets)}: {filename}"
        _answer_callback(client, token, callback_id, "Publicação concluída.")
        if message_id is not None:
            _edit_message(client, token, chat_id, int(message_id), receipt)
        logger.info("Post %s publicado nos canais solicitados e removido de output/.", filename)
        return

    if action == "defer":
        db.update_status_by_output_filename(filename, article_status="processed", post_status="deferred")
        pending_files.discard(filename)

        _answer_callback(client, token, callback_id, "Movido para Decidir Depois no painel web.")
        if message_id is not None:
            _edit_message(
                client,
                token,
                chat_id,
                int(message_id),
                f'⏳ Movido para "Decidir Depois" no painel: {filename}',
            )
        logger.info("Post %s movido para Decidir Depois (arquivo mantido em output/).", filename)
        return

    # action == "reject"
    db.update_status_by_output_filename(filename, article_status="rejected", post_status="rejected")
    target_path.unlink(missing_ok=True)
    pending_files.discard(filename)

    _answer_callback(client, token, callback_id, "Post reprovado e excluído.")
    if message_id is not None:
        _edit_message(
            client,
            token,
            chat_id,
            int(message_id),
            f"❌ Reprovado e excluído de output/: {filename}",
        )
    logger.info("Post %s reprovado, marcado como rejected e removido de output/.", filename)


def _poll_until_resolved(
    client: httpx.Client,
    token: str,
    chat_id: str,
    output_dir: Path,
    db: Database,
    pending_files: set[str],
) -> None:
    offset: int | None = None
    # Descarta updates antigos acumulados antes de iniciar o loop de revisão
    initial = _tg_call(
        client,
        token,
        "getUpdates",
        {"timeout": 0, "allowed_updates": ["callback_query"]},
    )
    for upd in initial.get("result", []):
        offset = int(upd["update_id"]) + 1

    logger.info("Aguardando decisão no Telegram para %d post(s)...", len(pending_files))
    while pending_files:
        params: dict[str, Any] = {
            "timeout": POLL_TIMEOUT_S,
            "allowed_updates": ["callback_query"],
        }
        if offset is not None:
            params["offset"] = offset

        updates = _tg_call(
            client,
            token,
            "getUpdates",
            params,
            timeout_s=POLL_TIMEOUT_S + 10.0,
        )
        for upd in updates.get("result", []):
            offset = int(upd["update_id"]) + 1
            cb = upd.get("callback_query")
            if cb:
                _handle_callback(client, token, chat_id, cb, output_dir, db, pending_files)


def send_post_for_async_review(
    md_path: Path,
    post_id: int | None = None,
    db: Database | None = None,
) -> tuple[int, str]:
    """Envia post para o Telegram com 3 botões e registra `awaiting_telegram` sem bloquear."""
    if not md_path.is_file():
        raise FileNotFoundError(f"Arquivo de post não encontrado: {md_path}")

    token, chat_id = _load_telegram_config()
    database = db or Database()
    row = database.get_post_by_filename(md_path.name)
    with httpx.Client() as client:
        message_id = _send_for_review(
            client,
            token,
            chat_id,
            md_path,
            viral_score=_row_viral_score(row),
            viral_signals_json=str(row.get("viral_signals_json") or "{}") if row else "{}",
        )

    resolved_post_id = post_id
    if resolved_post_id is None:
        if row:
            resolved_post_id = int(row["id"])
    if resolved_post_id is not None:
        database.set_post_telegram_info(
            resolved_post_id,
            message_id=message_id,
            chat_id=chat_id,
            status="awaiting_telegram",
        )
    return message_id, chat_id


def poll_telegram_updates_once(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    db: Database | None = None,
    timeout_s: int = 8,
    client: httpx.Client | None = None,
) -> int:
    """Executa um ciclo de `getUpdates` com `offset` persistido no SQLite."""
    token, chat_id = _load_telegram_config()
    database = db or Database()
    offset_raw = database.get_state("telegram_update_offset", "").strip()
    offset: int | None = int(offset_raw) if offset_raw.isdigit() else None

    params: dict[str, Any] = {
        "timeout": max(0, int(timeout_s)),
        "allowed_updates": ["callback_query"],
    }
    if offset is not None:
        params["offset"] = offset

    def _run_with_client(http_client: httpx.Client) -> int:
        updates = _tg_call(
            http_client,
            token,
            "getUpdates",
            params,
            timeout_s=max(10.0, float(timeout_s) + 8.0),
        )
        processed = 0
        pending_dummy: set[str] = set()
        for upd in updates.get("result", []):
            next_offset = int(upd["update_id"]) + 1
            cb = upd.get("callback_query")
            if cb:
                _handle_callback(
                    http_client,
                    token,
                    chat_id,
                    cb,
                    output_dir,
                    database,
                    pending_dummy,
                )
                processed += 1
            database.set_state("telegram_update_offset", str(next_offset))
        return processed

    if client is not None:
        return _run_with_client(client)
    with httpx.Client() as own_client:
        return _run_with_client(own_client)


def process_telegram_webhook_update(
    update: dict[str, Any],
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    db: Database | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Processa uma atualizaÃ§Ã£o recebida via webhook sem chamar `getUpdates`."""
    token, chat_id = _load_telegram_config()
    database = db or Database()
    callback = update.get("callback_query")
    if callback:
        own_client = client is None
        http_client = client or httpx.Client()
        try:
            _handle_callback(http_client, token, chat_id, callback, output_dir, database, set())
        finally:
            if own_client:
                http_client.close()
        return {"ok": True, "type": "callback_query"}

    # Only fresh message updates may trigger a pipeline. Editing an old command
    # must never enqueue another execution.
    message = update.get("message") or {}
    if not isinstance(message, dict):
        return {"ok": True, "type": "ignored"}
    chat = message.get("chat") or {}
    message_chat_id = str(chat.get("id", ""))
    if message_chat_id != str(chat_id):
        return {"ok": True, "type": "ignored"}

    if str(chat.get("type", "")).lower() in {"group", "supergroup"}:
        owner_user_id = (os.getenv("TELEGRAM_OWNER_USER_ID") or "").strip()
        sender_id = str((message.get("from") or {}).get("id", ""))
        if not owner_user_id or sender_id != owner_user_id:
            return {"ok": True, "type": "ignored"}

    text = str(message.get("text") or "").strip().lower()
    command = text.split(maxsplit=1)[0].split("@", 1)[0] if text else ""
    if command == "/solicitar_news":
        return {"ok": True, "type": "request_news"}
    return {"ok": True, "type": "ignored"}


def configure_telegram_webhook(webhook_url: str, secret_token: str) -> dict[str, Any]:
    """Aponta o bot para uma URL HTTPS e registra `/solicitar_news` no menu do bot."""
    parsed = urlparse(webhook_url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("A URL do webhook precisa ser uma URL HTTPS pÃºblica vÃ¡lida.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret_token or ""):
        raise ValueError("O segredo do webhook precisa ter entre 32 e 256 caracteres seguros.")
    token, chat_id = _load_telegram_config()
    with httpx.Client() as client:
        result = _tg_call(
            client,
            token,
            "setWebhook",
            {
                "url": webhook_url.strip(),
                "secret_token": secret_token,
                "allowed_updates": ["message", "callback_query"],
            },
        )
        _tg_call(
            client,
            token,
            "setMyCommands",
            {
                "commands": [
                    {
                        "command": "solicitar_news",
                        "description": "Executar Modo Real e gerar nova publicação",
                    }
                ],
                "scope": {"type": "chat", "chat_id": chat_id},
            },
        )
        return result


def send_telegram_message(text: str) -> None:
    """Envia recibo curto de status para o chat privado configurado no Telegram."""
    token, chat_id = _load_telegram_config()
    with httpx.Client() as client:
        _tg_call(client, token, "sendMessage", {"chat_id": chat_id, "text": text[:TELEGRAM_MAX_TEXT]})


def reconcile_telegram_messages(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    db: Database | None = None,
) -> dict[str, Any]:
    """Sincroniza `output/` com SQLite e remove botões de mensagens antigas no Telegram."""
    database = db or Database()
    summary = database.sync_output_and_reconcile(output_dir, promote_legacy_to_deferred=True)
    buttons = summary.get("telegram_buttons_to_clear") or []
    cleared = 0
    if buttons:
        try:
            token, _ = _load_telegram_config()
            with httpx.Client() as client:
                for chat_id, msg_id in buttons:
                    try:
                        _clear_reply_markup(client, token, chat_id, msg_id)
                        cleared += 1
                    except TelegramReviewError as exc:
                        logger.debug("Botões da msg_id=%s já limpos ou indisponíveis: %s", msg_id, exc)
        except TelegramReviewError:
            pass
    summary["telegram_buttons_cleared"] = cleared
    return summary


def review_post_file(md_path: Path, db: Database | None = None) -> None:
    """Envia um arquivo específico de output/ para revisão no Telegram e aguarda decisão."""
    if not md_path.is_file():
        raise FileNotFoundError(f"Arquivo de post não encontrado: {md_path}")

    token, chat_id = _load_telegram_config()
    database = db or Database()
    pending_files = {md_path.name}

    with httpx.Client() as client:
        row = database.get_post_by_filename(md_path.name)
        _send_for_review(
            client,
            token,
            chat_id,
            md_path,
            viral_score=_row_viral_score(row),
            viral_signals_json=str(row.get("viral_signals_json") or "{}") if row else "{}",
        )
        _poll_until_resolved(client, token, chat_id, md_path.parent, database, pending_files)


def review_pending_posts(output_dir: Path = DEFAULT_OUTPUT_DIR, db: Database | None = None) -> int:
    """Envia até Top N `.md` em ordem de viralidade e aguarda decisões."""
    if not output_dir.exists():
        logger.info("Pasta %s não existe; nada para revisar.", output_dir)
        return 0

    database = db or Database()
    ranked_files: list[tuple[float, int, Path, dict[str, Any] | None]] = []
    for path in output_dir.glob("*.md"):
        if not path.is_file():
            continue
        row = database.get_post_by_filename(path.name)
        if row and (
            row.get("status") in {"awaiting_telegram", "deferred", "published", "rejected"}
            or row.get("article_status") in {"published", "rejected"}
        ):
            continue
        score = _row_viral_score(row) or 0.0
        ranked_files.append((score, int(row.get("id") or 0) if row else 0, path, row))
    try:
        top_n = max(1, min(20, int(os.getenv("TOP_N_PER_CYCLE", "3"))))
    except ValueError:
        top_n = 3
    selected = sorted(ranked_files, key=lambda entry: (entry[0], entry[1]), reverse=True)[:top_n]
    files = [entry[2] for entry in selected]
    rows_by_filename = {entry[2].name: entry[3] for entry in selected}
    if not files:
        logger.info("Nenhum post pendente em %s para revisão.", output_dir)
        return 0

    token, chat_id = _load_telegram_config()
    pending_files: set[str] = set()

    with httpx.Client() as client:
        for md_path in files:
            row = rows_by_filename[md_path.name]
            _send_for_review(
                client,
                token,
                chat_id,
                md_path,
                viral_score=_row_viral_score(row),
                viral_signals_json=str(row.get("viral_signals_json") or "{}") if row else "{}",
            )
            pending_files.add(md_path.name)
        _poll_until_resolved(client, token, chat_id, output_dir, database, pending_files)

    return len(files)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    install_secret_log_filter()
    try:
        total = review_pending_posts()
        print(f"Revisão finalizada ({total} post(s) processado(s)).")
    except TelegramReviewError as exc:
        logger.error("Erro no bot de revisão do Telegram: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
