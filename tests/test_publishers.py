from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.db.database import Database
from src.publish.base import BasePublisher, PublishResult, PublisherError
from src.publish.bluesky_client import BlueskyPublisher
from src.publish.linkedin_client import LinkedInPublisher


def test_publisher_contract_and_linkedin_adapter() -> None:
    published: list[str] = []
    publisher = LinkedInPublisher(publish_fn=lambda text: published.append(text) or "li-123")

    assert isinstance(publisher, BasePublisher)
    assert publisher.format_content(" Texto (com) [marcação] ") == r"Texto \(com\) \[marcação\]"
    result = publisher.publish(" Texto (com) ")

    assert result == PublishResult(platform="linkedin", post_id="li-123")
    assert published == [r"Texto \(com\)"]


def test_bluesky_format_limits_and_empty_input() -> None:
    publisher = BlueskyPublisher(handle="owner.test", app_password="app-pass")
    formatted = publisher.format_content("x" * 500)

    assert len(formatted) == 300
    assert formatted.endswith("…")
    with pytest.raises(PublisherError, match="vazio"):
        publisher.publish("  ")


def test_bluesky_publish_uses_mocked_atproto_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict, dict]] = []

    class FakeResponse:
        def __init__(self, payload: dict, status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict:
            return self._payload

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            assert timeout > 0

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, url: str, json: dict, headers: dict | None = None) -> FakeResponse:
            calls.append((url, json, headers or {}))
            if url.endswith("createSession"):
                return FakeResponse({"accessJwt": "fake-jwt", "did": "did:plc:fake"})
            return FakeResponse({"uri": "at://did:plc:fake/app.bsky.feed.post/abc"})

    monkeypatch.setattr("src.publish.bluesky_client.httpx.Client", FakeClient)
    result = BlueskyPublisher(handle="owner.test", app_password="fake-app-password").publish("Olá Bluesky")

    assert result.platform == "bluesky"
    assert result.post_id.endswith("/abc")
    assert len(calls) == 2
    assert calls[0][1] == {"identifier": "owner.test", "password": "fake-app-password"}
    assert calls[1][1]["record"]["text"] == "Olá Bluesky"
    assert calls[1][2]["Authorization"] == "Bearer fake-jwt"


def test_bluesky_rejects_auth_without_logging_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        status_code = 401

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, *args: object, **kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr("src.publish.bluesky_client.httpx.Client", FakeClient)
    with pytest.raises(PublisherError, match="HTTP 401") as error:
        BlueskyPublisher(handle="owner.test", app_password="fake-app-password").publish("texto")
    assert "fake-app-password" not in str(error.value)


def test_post_publication_status_is_persisted_per_network(tmp_path: Path) -> None:
    db = Database(tmp_path / "publish.db")
    db.upsert_article("https://example.test/story", "Story", source="Test")
    article = db.get_next_pending_article()
    assert article is not None
    post_id = db.save_post(article["id"], "Story", "Hook", "Body", "draft", True, "story.md", "Short copy")

    db.update_post_publication_status(post_id, "linkedin", "published", external_post_id="li-123")
    db.update_post_publication_status(post_id, "bluesky", "failed", error="connection unavailable")
    saved = db.get_post(post_id)
    assert saved is not None
    statuses = json.loads(saved["publication_status_json"])
    assert statuses["linkedin"]["post_id"] == "li-123"
    assert statuses["linkedin"]["status"] == "published"
    assert statuses["bluesky"]["status"] == "failed"
    assert statuses["bluesky"]["error"] == "connection unavailable"
    assert saved["short_social"] == "Short copy"


def test_posts_schema_migrates_publication_fields(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "old-schema.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                url_hash TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            );
            CREATE TABLE posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id INTEGER NOT NULL,
                titulo TEXT NOT NULL,
                gancho TEXT NOT NULL,
                corpo TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                preflight_ok INTEGER NOT NULL DEFAULT 0,
                output_path TEXT NOT NULL DEFAULT ''
            );
            """
        )

    Database(db_path)
    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    assert {"short_social", "publication_status_json"}.issubset(columns)
