"""Bluesky publisher using the public AT Protocol XRPC endpoints."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import dotenv_values

from src.publish.base import BasePublisher, PublishResult, PublisherError

BLUESKY_SESSION_URL = "https://bsky.social/xrpc/com.atproto.server.createSession"
BLUESKY_RECORD_URL = "https://bsky.social/xrpc/com.atproto.repo.createRecord"
BLUESKY_MAX_CHARACTERS = 300
REQUEST_TIMEOUT_S = 20.0


def _default_env_path() -> Path:
    state_root = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or Path(__file__).resolve().parents[2])
    return state_root / ".env"


class BlueskyPublisher(BasePublisher):
    """Publisher adapter for text-only Bluesky posts."""

    platform = "bluesky"

    def __init__(
        self,
        handle: str | None = None,
        app_password: str | None = None,
        env_path: Path | None = None,
    ) -> None:
        self._handle = handle
        self._app_password = app_password
        self._env_path = env_path or _default_env_path()

    def format_content(self, text: str) -> str:
        content = str(text or "").strip()
        if len(content) <= BLUESKY_MAX_CHARACTERS:
            return content
        return content[: BLUESKY_MAX_CHARACTERS - 1].rstrip() + "…"

    def _credentials(self) -> tuple[str, str]:
        values = dotenv_values(self._env_path) if self._env_path.is_file() else {}
        handle = (self._handle or os.getenv("BLUESKY_HANDLE") or values.get("BLUESKY_HANDLE") or "").strip()
        app_password = (
            self._app_password
            or os.getenv("BLUESKY_APP_PASSWORD")
            or values.get("BLUESKY_APP_PASSWORD")
            or ""
        ).strip()
        if not handle or not app_password:
            raise PublisherError("bluesky", "Configure BLUESKY_HANDLE e BLUESKY_APP_PASSWORD.")
        return handle, app_password

    def publish(self, text: str) -> PublishResult:
        content = self.format_content(text)
        if not content:
            raise PublisherError("bluesky", "O texto do post está vazio.")
        handle, app_password = self._credentials()
        try:
            with httpx.Client(timeout=REQUEST_TIMEOUT_S) as client:
                session = client.post(
                    BLUESKY_SESSION_URL,
                    json={"identifier": handle, "password": app_password},
                )
                if session.status_code != 200:
                    raise PublisherError("bluesky", f"Bluesky recusou a autenticação (HTTP {session.status_code}).")
                session_data = session.json()
                access_jwt = str(session_data.get("accessJwt") or "").strip()
                did = str(session_data.get("did") or "").strip()
                if not access_jwt or not did:
                    raise PublisherError("bluesky", "Bluesky retornou uma sessão incompleta.")

                created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                response = client.post(
                    BLUESKY_RECORD_URL,
                    headers={"Authorization": f"Bearer {access_jwt}"},
                    json={
                        "repo": did,
                        "collection": "app.bsky.feed.post",
                        "record": {
                            "$type": "app.bsky.feed.post",
                            "text": content,
                            "createdAt": created_at,
                        },
                    },
                )
        except PublisherError:
            raise
        except ValueError as exc:
            raise PublisherError("bluesky", "Bluesky retornou uma resposta inválida.") from exc
        except httpx.HTTPError as exc:
            raise PublisherError("bluesky", "Falha de rede ao publicar no Bluesky.") from exc

        if response.status_code != 200:
            raise PublisherError("bluesky", f"Bluesky recusou a publicação (HTTP {response.status_code}).")
        post_uri = str(response.json().get("uri") or "").strip()
        if not post_uri:
            raise PublisherError("bluesky", "Bluesky não retornou o identificador do post.")
        return PublishResult(platform=self.platform, post_id=post_uri)
