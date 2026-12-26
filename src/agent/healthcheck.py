"""Diagnóstico obrigatório de saúde da API Gemini antes de executar o pipeline real."""

from __future__ import annotations

import logging
import os
import re
import socket
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

from src.publish.linkedin_client import LinkedInError, get_userinfo

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"


def get_default_env_path() -> Path:
    """Resolve o caminho padrão do `.env`, priorizando `NEWPOSTDIN_STATE_DIR`."""
    state_dir = (os.getenv("NEWPOSTDIN_STATE_DIR") or "").strip()
    return Path(state_dir) / ".env" if state_dir else PROJECT_ROOT / ".env"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
FALLBACK_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
)
RETRY_WAIT_SECONDS = 2
MAX_ATTEMPTS_PER_MODEL = 2

_PLACEHOLDER_MARKERS = (
    "sua_chave_aqui",
    "seu_token_aqui",
    "your_api_key",
    "your_key_here",
    "coloque_sua_chave",
    "inserir_chave",
    "changeme",
    "example",
    "exemplo",
    "placeholder",
)


class HealthcheckError(RuntimeError):
    """Erro traduzido durante uma das 3 etapas do diagnóstico da API Gemini."""

    def __init__(self, etapa: int, message: str) -> None:
        super().__init__(message)
        self.etapa = etapa


def mask_api_key(api_key: str) -> str:
    """Mascara a chave exibindo apenas os 6 primeiros e 4 últimos caracteres."""
    if len(api_key) <= 10:
        return "***"
    return f"{api_key[:6]}...{api_key[-4:]}"


_BOT_URL_RE = re.compile(r"(bot)(\d{5,}:[A-Za-z0-9_-]{8,})")
_BEARER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._-]{8,})", re.IGNORECASE)
_ENV_SECRET_KEYS = ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "LINKEDIN_ACCESS_TOKEN")


def sanitize_secrets(text: str) -> str:
    """Mascara tokens de bot Telegram, Bearer tokens e segredos do ambiente em strings de log."""
    out = text
    for key in _ENV_SECRET_KEYS:
        val = (os.getenv(key) or "").strip()
        if len(val) >= 6 and val in out:
            out = out.replace(val, mask_api_key(val))
    out = _BOT_URL_RE.sub(lambda m: f"{m.group(1)}{mask_api_key(m.group(2))}", out)
    out = _BEARER_RE.sub(lambda m: f"{m.group(1)}{mask_api_key(m.group(2))}", out)
    return out


class SecretMaskingFilter(logging.Filter):
    """Filtro de logging que mascara tokens/segredos preservando endpoints e status HTTP."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            masked = sanitize_secrets(rendered)
            if masked != rendered:
                record.msg = masked
                record.args = ()
        except Exception:
            pass
        return True


def install_secret_log_filter() -> None:
    """Aplica SecretMaskingFilter nos handlers do logger raiz para evitar vazamento em httpx/CLI."""
    root = logging.getLogger()
    for handler in root.handlers:
        if not any(isinstance(flt, SecretMaskingFilter) for flt in handler.filters):
            handler.addFilter(SecretMaskingFilter())


def _check_env_exists(env_path: Path) -> None:
    if not env_path.is_file():
        raise HealthcheckError(
            1,
            f"Arquivo .env não encontrado em: {env_path}\n"
            "Crie o arquivo .env na raiz do projeto com o formato:\n"
            "GEMINI_API_KEY=AIzaSy...",
        )


def _load_and_validate_key(env_path: Path) -> str:
    if env_path.is_file():
        load_dotenv(dotenv_path=env_path, override=True)
    raw_value = os.getenv("GEMINI_API_KEY")

    if raw_value is None or not raw_value.strip():
        if not env_path.is_file():
            raise HealthcheckError(
                1,
                f"Arquivo .env não encontrado em: {env_path}\n"
                "Configure GEMINI_API_KEY no ambiente ou crie o arquivo .env com o formato:\n"
                "GEMINI_API_KEY=AIzaSy...",
            )
        raise HealthcheckError(
            2,
            "Variável GEMINI_API_KEY ausente ou vazia no arquivo .env. "
            "Defina GEMINI_API_KEY=AIzaSy... sem aspas nem espaços.",
        )

    raw_value = raw_value.strip() if not any(ch.isspace() for ch in raw_value) else raw_value

    if any(ch.isspace() for ch in raw_value) or '"' in raw_value or "'" in raw_value:
        raise HealthcheckError(
            2,
            "GEMINI_API_KEY contém espaços ou aspas sobrando. "
            "Remova espaços e aspas no .env (ex.: GEMINI_API_KEY=AIzaSy...).",
        )

    lowered = raw_value.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS) or len(raw_value) < 20:
        raise HealthcheckError(
            2,
            "GEMINI_API_KEY parece ser um valor de exemplo ou incompleto. "
            "Substitua por uma chave real gerada no Google AI Studio.",
        )

    logger.info("GEMINI_API_KEY carregada: %s", mask_api_key(raw_value))
    return raw_value


def _is_transient_error(exc: errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    message = str(getattr(exc, "message", "") or exc).upper()
    combined = f"{status} {message}"
    return (
        code in (429, 503)
        or "UNAVAILABLE" in combined
        or "RESOURCE_EXHAUSTED" in combined
    )


def _is_model_not_found(exc: errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    message = str(getattr(exc, "message", "") or exc).upper()
    return code == 404 or "NOT_FOUND" in f"{status} {message}"


def get_fallback_models(primary_model: str | None = None) -> list[str]:
    """Monta lista ordenada sem duplicatas começando por GEMINI_MODEL."""
    env_model = (primary_model or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    candidates = [env_model or DEFAULT_GEMINI_MODEL, *FALLBACK_GEMINI_MODELS]
    return list(dict.fromkeys(m for m in candidates if m))


def gerar_com_fallback(
    client: genai.Client,
    contents: Any,
    config: types.GenerateContentConfig | dict[str, Any] | None = None,
    *,
    primary_model: str | None = None,
) -> Any:
    """Chama generate_content com retry (2x, 2s em 503/429) e fallback entre modelos."""
    modelos = get_fallback_models(primary_model)
    last_error: errors.APIError | None = None

    for idx, model_name in enumerate(modelos):
        has_next = idx < len(modelos) - 1
        for attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
            try:
                return client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
            except errors.APIError as exc:
                last_error = exc
                if _is_transient_error(exc):
                    if attempt < MAX_ATTEMPTS_PER_MODEL:
                        logger.warning(
                            "Modelo %s indisponível/sobrecarregado (HTTP %s). Tentando novamente em %ds...",
                            model_name,
                            getattr(exc, "code", "?"),
                            RETRY_WAIT_SECONDS,
                        )
                        time.sleep(RETRY_WAIT_SECONDS)
                        continue
                    if has_next:
                        logger.warning(
                            "Modelo %s falhou após %d tentativas (HTTP %s). Alternando para %s.",
                            model_name,
                            MAX_ATTEMPTS_PER_MODEL,
                            getattr(exc, "code", "?"),
                            modelos[idx + 1],
                        )
                        break
                    raise
                if _is_model_not_found(exc) and has_next:
                    logger.warning(
                        "Modelo %s não encontrado (404). Alternando para %s.",
                        model_name,
                        modelos[idx + 1],
                    )
                    break
                raise

    if last_error is not None:
        raise last_error
    raise RuntimeError("Nenhum modelo Gemini disponível na lista de fallback.")


def translate_api_error(exc: errors.APIError) -> str:
    """Traduz erro da API Gemini para instrução objetiva em português."""
    code = getattr(exc, "code", None)
    status = str(getattr(exc, "status", "") or "").upper()
    message = str(getattr(exc, "message", "") or exc).upper()
    combined = f"{status} {message}"

    if "API_KEY_INVALID" in combined or code == 400:
        return "Chave de API inválida ou malformada. Gere uma nova no Google AI Studio."
    if code in (401, 403) or "PERMISSION_DENIED" in combined or "UNAUTHENTICATED" in combined:
        return "Acesso negado: conta pausada, projeto sem permissão na API Gemini ou chave revogada."
    if code == 429 or "RESOURCE_EXHAUSTED" in combined:
        return "Limite de tokens ou requisições por minuto atingido (cota excedida ou falta de faturamento/créditos)."
    if code == 404 or "NOT_FOUND" in combined:
        return "Modelo não encontrado ou indisponível para esta chave."
    if code in (500, 503) or "UNAVAILABLE" in combined or "INTERNAL" in combined:
        return "Instabilidade temporária nos servidores do Google. Tente novamente em alguns minutos."
    return f"Erro inesperado da API Gemini (HTTP {code or '?'}): {getattr(exc, 'message', exc)}"


def _test_api_connection(api_key: str, model: str | None = None) -> None:
    try:
        client = genai.Client(api_key=api_key)
        gerar_com_fallback(
            client,
            contents="Responda apenas: OK",
            config=types.GenerateContentConfig(max_output_tokens=5),
            primary_model=model,
        )
    except errors.APIError as exc:
        raise HealthcheckError(3, translate_api_error(exc)) from exc
    except (httpx.HTTPError, OSError, TimeoutError, ConnectionError, socket.gaierror) as exc:
        raise HealthcheckError(
            3,
            "Sem conexão com generativelanguage.googleapis.com. "
            "Verifique internet, firewall ou proxy.",
        ) from exc
    except Exception as exc:
        raise HealthcheckError(3, f"Falha inesperada ao testar API Gemini: {exc}") from exc


def run_gemini_healthcheck(
    env_path: Path | None = None,
    model: str | None = None,
) -> str:
    """Executa em ordem as verificações da API Gemini e retorna a chave mascarada."""
    effective_env_path = env_path if env_path is not None else get_default_env_path()
    api_key = _load_and_validate_key(effective_env_path)
    modelos = get_fallback_models(model)
    logger.info("Testando conexão mínima com o modelo %s...", modelos[0])
    _test_api_connection(api_key, model=modelos[0])
    masked = mask_api_key(api_key)
    logger.info("API Gemini operacional (chave %s, modelo inicial %s).", masked, modelos[0])
    return masked


def run_telegram_healthcheck(env_path: Path | None = None) -> tuple[str, str]:
    """Valida TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID via getMe e getChat sem enviar mensagens."""
    effective_env_path = env_path if env_path is not None else get_default_env_path()
    if effective_env_path.is_file():
        load_dotenv(dotenv_path=effective_env_path, override=True)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise HealthcheckError(
            4,
            "TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID devem estar configurados no .env.",
        )

    base = f"https://api.telegram.org/bot{token}"
    try:
        me_resp = httpx.get(f"{base}/getMe", timeout=15.0)
    except httpx.HTTPError as exc:
        raise HealthcheckError(4, f"Sem conexão com api.telegram.org (getMe): {exc}") from exc

    if me_resp.status_code != 200 or not me_resp.json().get("ok"):
        raise HealthcheckError(
            4,
            f"TELEGRAM_BOT_TOKEN inválido ou recusado em getMe (HTTP {me_resp.status_code}).",
        )
    bot_username = str((me_resp.json().get("result") or {}).get("username") or "?")

    try:
        chat_resp = httpx.post(f"{base}/getChat", json={"chat_id": chat_id}, timeout=15.0)
    except httpx.HTTPError as exc:
        raise HealthcheckError(4, f"Sem conexão com api.telegram.org (getChat): {exc}") from exc

    if chat_resp.status_code != 200 or not chat_resp.json().get("ok"):
        desc = ""
        try:
            desc = str(chat_resp.json().get("description") or "")
        except Exception:
            pass
        raise HealthcheckError(
            4,
            f"TELEGRAM_CHAT_ID inválido ou inacessível em getChat (HTTP {chat_resp.status_code}"
            f"{f': {desc}' if desc else ''}).",
        )
    validated_chat_id = str((chat_resp.json().get("result") or {}).get("id") or chat_id)
    logger.info("API Telegram operacional (bot @%s, chat_id=%s).", bot_username, validated_chat_id)
    return bot_username, validated_chat_id


def run_linkedin_healthcheck(env_path: Path | None = None) -> tuple[str, str]:
    """Valida LINKEDIN_ACCESS_TOKEN via /v2/userinfo e registra nome e sub do perfil."""
    effective_env_path = env_path if env_path is not None else get_default_env_path()
    if effective_env_path.is_file():
        load_dotenv(dotenv_path=effective_env_path, override=True)

    try:
        info = get_userinfo()
    except LinkedInError as exc:
        raise HealthcheckError(5, str(exc)) from exc

    name = (info.get("name") or "").strip() or "Perfil autenticado"
    sub = str(info["sub"]).strip()
    logger.info("API LinkedIn operacional (perfil=%s, sub=%s).", name, sub)
    return name, sub


def run_all_healthchecks(
    env_path: Path | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Executa em sequência os diagnósticos Gemini, Telegram e LinkedIn."""
    effective_env_path = env_path if env_path is not None else get_default_env_path()
    gemini_masked = run_gemini_healthcheck(env_path=effective_env_path, model=model)
    tg_user, tg_chat = run_telegram_healthcheck(env_path=effective_env_path)
    li_name, li_sub = run_linkedin_healthcheck(env_path=effective_env_path)
    return {
        "gemini_key": gemini_masked,
        "telegram_bot": tg_user,
        "telegram_chat_id": tg_chat,
        "linkedin_name": li_name,
        "linkedin_sub": li_sub,
    }
