"""OAuth 2.0 publisher and X-only source-link sanitizer."""

from __future__ import annotations

import re
from collections.abc import Callable

import httpx

from src.publish.base import BasePublisher, PublishResult, PublisherError

X_POSTS_URL = "https://api.x.com/2/tweets"
X_MAX_CHARACTERS = 280
REQUEST_TIMEOUT_S = 20.0

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\(\s*(?:https?://|www\.)[^)]*\)", re.IGNORECASE)
_URL_RE = re.compile(r"\b(?:https?://|www\.)[^\s<>]+", re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"(?<![@\w])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?::\d+)?(?:/[^\s<>]*)?",
    re.IGNORECASE,
)
_SOURCE_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(fontes?)\s*:\s*(.*)$", re.IGNORECASE)
_EDGE_ORPHANS_RE = re.compile(r"^[\s\-–—:;,()[\]{}]+|[\s\-–—:;,()[\]{}]+$")
_EMPTY_GROUPS_RE = re.compile(r"\(\s*\)|\[\s*\]")


def _remove_urls(text: str) -> str:
    """Remove URL/domain tokens but keep sentence punctuation after a link."""
    trailing = ".,;:!?)]}»”'\""

    def remove_match(match: re.Match[str]) -> str:
        token = match.group(0)
        return token[len(token.rstrip(trailing)) :]

    text = _URL_RE.sub(remove_match, text)
    return _DOMAIN_RE.sub(remove_match, text)


def sanitize_x_content(text: str) -> str:
    """Remove link syntax and URLs while keeping source names for X only."""
    output: list[str] = []
    source_label = ""
    normalized = re.sub(r"\s+(?=fontes?\s*:)", "\n", str(text or ""), flags=re.IGNORECASE)
    for raw_line in normalized.splitlines():
        line = raw_line.strip()
        if not line:
            source_label = ""
            continue
        source_match = _SOURCE_LINE_RE.match(line)
        if source_match:
            label = "Fontes" if source_match.group(1).lower() == "fontes" else "Fonte"
            source_label = label
            line = source_match.group(2)
        elif source_label:
            label = source_label
            line = re.sub(r"^\s*[-*]\s*", "", line)
        else:
            label = ""

        if label:
            line = _MARKDOWN_LINK_RE.sub(r"\1", line)
            line = _remove_urls(line)
            line = _EDGE_ORPHANS_RE.sub("", re.sub(r"\s+", " ", line))
            line = _EMPTY_GROUPS_RE.sub("", line)
            line = re.sub(r"\s*[-–—:;,|•]+\s*$", "", line).strip()
            if line:
                output.append(f"{label}: {line}")
            continue

        line = _MARKDOWN_LINK_RE.sub(r"\1", line)
        line = _remove_urls(line)
        line = re.sub(r"\s+", " ", line)
        line = _EDGE_ORPHANS_RE.sub("", line)
        line = _EMPTY_GROUPS_RE.sub("", line)
        line = re.sub(r"\s+([,.;!?])", r"\1", line)
        line = re.sub(r"([,;|•])\s*(?=[,;|•]|$)", "", line).strip()
        if line:
            output.append(line)
    return "\n".join(output).strip()


def _default_access_token() -> str:
    # Keep OAuth refresh and private token persistence in the existing settings service.
    from src.web.services import get_x_access_token

    return get_x_access_token()


class XPublisher(BasePublisher):
    """Publish text to X using the account authorized through OAuth 2.0."""

    platform = "x"

    def __init__(self, access_token_provider: Callable[[], str] | None = None) -> None:
        self._access_token_provider = access_token_provider or _default_access_token

    def format_content(self, text: str) -> str:
        content = sanitize_x_content(text)
        if len(content) <= X_MAX_CHARACTERS:
            return content
        return content[: X_MAX_CHARACTERS - 1].rstrip() + "…"

    def publish(self, text: str) -> PublishResult:
        content = self.format_content(text)
        if not content:
            raise PublisherError("x", "O texto do post ficou vazio após remover os links.")
        try:
            access_token = str(self._access_token_provider() or "").strip()
        except Exception as exc:
            raise PublisherError("x", "Não foi possível obter um token OAuth 2.0 válido do X.") from exc
        if not access_token:
            raise PublisherError("x", "Conecte a conta do X com OAuth 2.0 antes de publicar.")

        try:
            with httpx.Client(timeout=REQUEST_TIMEOUT_S) as client:
                response = client.post(
                    X_POSTS_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={"text": content},
                )
            if response.status_code not in {200, 201}:
                raise PublisherError("x", f"O X recusou a publicação (HTTP {response.status_code}).")
            data = response.json().get("data") or {}
        except PublisherError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise PublisherError("x", "Falha de rede ou resposta inválida ao publicar no X.") from exc

        post_id = str(data.get("id") or "").strip()
        if not post_id:
            raise PublisherError("x", "O X não retornou o identificador da publicação.")
        return PublishResult(platform=self.platform, post_id=post_id)
