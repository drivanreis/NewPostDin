"""Diagnóstico obrigatório de saúde da API Gemini antes de executar o pipeline real."""

from __future__ import annotations

import logging
import os
import socket
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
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


def _check_env_exists(env_path: Path) -> None:
    if not env_path.is_file():
        raise HealthcheckError(
            1,
            f"Arquivo .env não encontrado em: {env_path}\n"
            "Crie o arquivo .env na raiz do projeto com o formato:\n"
            "GEMINI_API_KEY=AIzaSy...",
        )


def _load_and_validate_key(env_path: Path) -> str:
    load_dotenv(dotenv_path=env_path, override=True)
    raw_value = os.getenv("GEMINI_API_KEY")

    if raw_value is None or not raw_value.strip():
        raise HealthcheckError(
            2,
            "Variável GEMINI_API_KEY ausente ou vazia no arquivo .env. "
            "Defina GEMINI_API_KEY=AIzaSy... sem aspas nem espaços.",
        )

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
    env_path: Path = DEFAULT_ENV_PATH,
    model: str | None = None,
) -> str:
    """Executa em ordem as 3 verificações da API Gemini e retorna a chave mascarada."""
    _check_env_exists(env_path)
    api_key = _load_and_validate_key(env_path)
    modelos = get_fallback_models(model)
    logger.info("Testando conexão mínima com o modelo %s...", modelos[0])
    _test_api_connection(api_key, model=modelos[0])
    masked = mask_api_key(api_key)
    logger.info("API Gemini operacional (chave %s, modelo inicial %s).", masked, modelos[0])
    return masked
