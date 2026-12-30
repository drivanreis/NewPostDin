"""Cliente oficial da API REST do LinkedIn para publicação no perfil pessoal."""

from __future__ import annotations

import os
import re
from pathlib import Path
from collections.abc import Callable
from typing import Any

import httpx
from dotenv import load_dotenv

from src.publish.base import BasePublisher, PublishResult

PROJECT_ROOT = Path(__file__).resolve().parents[2]
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
POSTS_URL = "https://api.linkedin.com/rest/posts"
LINKEDIN_VERSION = "202611"
REQUEST_TIMEOUT_S = 20.0


class LinkedInError(RuntimeError):
    """Erro retornado ao consultar perfil ou publicar na API do LinkedIn."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _default_env_path() -> Path:
    state_dir = (os.getenv("NEWPOSTDIN_STATE_DIR") or "").strip()
    return Path(state_dir) / ".env" if state_dir else PROJECT_ROOT / ".env"


def _resolve_token(access_token: str | None = None) -> str:
    if not access_token:
        env_path = _default_env_path()
        if env_path.is_file():
            load_dotenv(dotenv_path=env_path, override=False)
    token = (access_token or os.getenv("LINKEDIN_ACCESS_TOKEN", "")).strip()
    if not token:
        raise LinkedInError(
            401,
            "LINKEDIN_ACCESS_TOKEN não configurado no ambiente ou .env.",
        )
    return token


def escape_linkedin_commentary(text: str) -> str:
    """Escapa apenas parênteses e colchetes para a API do LinkedIn, preservando '#'."""
    return re.sub(r"(?<!\\)([()\[\]])", r"\\\1", text)


def get_userinfo(access_token: str | None = None) -> dict[str, Any]:
    """Consulta `/v2/userinfo` e retorna os dados do perfil autenticado (incluindo `sub` e `name`)."""
    token = _resolve_token(access_token)
    try:
        resp = httpx.get(
            USERINFO_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=REQUEST_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise LinkedInError(502, f"Falha de rede ao consultar userinfo do LinkedIn: {exc}") from exc

    if resp.status_code == 401:
        raise LinkedInError(
            401,
            "Token do LinkedIn expirado (validade de 60 dias) ou inválido. "
            "Renove o LINKEDIN_ACCESS_TOKEN no LinkedIn OAuth 2.0 Tools.",
        )
    if resp.status_code != 200:
        raise LinkedInError(
            resp.status_code,
            f"Falha ao obter userinfo do LinkedIn (HTTP {resp.status_code}): {resp.text[:300]}",
        )

    data = resp.json()
    sub = (data.get("sub") or "").strip()
    if not sub:
        raise LinkedInError(502, "Resposta de /v2/userinfo sem campo 'sub'.")
    return data


def get_person_urn(access_token: str | None = None) -> str:
    """Reutiliza o `sub` de `/v2/userinfo` para montar `urn:li:person:{sub}`."""
    data = get_userinfo(access_token)
    return f"urn:li:person:{str(data['sub']).strip()}"


def publish_post(text: str, access_token: str | None = None) -> str:
    """Publica post de texto no LinkedIn e retorna o ID do header `x-restli-id`."""
    token = _resolve_token(access_token)
    author_urn = get_person_urn(token)

    payload = {
        "author": author_urn,
        "commentary": escape_linkedin_commentary(text),
        "visibility": "PUBLIC",
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Linkedin-Version": LINKEDIN_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }

    try:
        resp = httpx.post(
            POSTS_URL,
            headers=headers,
            json=payload,
            timeout=REQUEST_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise LinkedInError(502, f"Falha de rede ao publicar no LinkedIn: {exc}") from exc

    if resp.status_code != 201:
        raise LinkedInError(
            resp.status_code,
            f"LinkedIn recusou a publicação (HTTP {resp.status_code}): {resp.text[:400]}",
        )

    post_id = (resp.headers.get("x-restli-id") or "").strip()
    if not post_id:
        raise LinkedInError(502, "LinkedIn retornou HTTP 201 sem header 'x-restli-id'.")
    return post_id


class LinkedInPublisher(BasePublisher):
    """Publisher adapter for the existing LinkedIn REST client."""

    platform = "linkedin"

    def __init__(self, publish_fn: Callable[[str], str] | None = None) -> None:
        self._publish_fn = publish_fn or publish_post

    def format_content(self, text: str) -> str:
        return escape_linkedin_commentary(text.strip())

    def publish(self, text: str) -> PublishResult:
        post_id = self._publish_fn(self.format_content(text))
        return PublishResult(platform=self.platform, post_id=post_id)
