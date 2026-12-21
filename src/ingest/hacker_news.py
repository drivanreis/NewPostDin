"""Leitura limitada de sinais públicos da API oficial do Hacker News."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

import httpx

HN_API_BASE = "https://hacker-news.firebaseio.com/v0"
HN_STORY_LIMIT = 30
HN_TIMEOUT_SECONDS = 5.0


def fetch_hn_stories(
    limit: int = HN_STORY_LIMIT,
    *,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Fetch a bounded slice of top stories; individual unavailable items are skipped."""
    safe_limit = max(0, min(int(limit), 50))
    if safe_limit == 0:
        return []
    owns_client = client is None
    http_client = client or httpx.Client(timeout=HN_TIMEOUT_SECONDS, follow_redirects=False)
    try:
        response = http_client.get(f"{HN_API_BASE}/topstories.json")
        response.raise_for_status()
        item_ids = response.json()
        if not isinstance(item_ids, list):
            return []
        stories: list[dict[str, Any]] = []
        for item_id in item_ids[:safe_limit]:
            if not isinstance(item_id, int) or item_id <= 0:
                continue
            try:
                item_response = http_client.get(f"{HN_API_BASE}/item/{item_id}.json")
                item_response.raise_for_status()
                item = item_response.json()
            except (httpx.HTTPError, ValueError):
                continue
            if (
                isinstance(item, dict)
                and item.get("type") == "story"
                and not item.get("deleted")
                and not item.get("dead")
                and isinstance(item.get("title"), str)
            ):
                stories.append(item)
        return stories
    finally:
        if owns_client:
            http_client.close()


def _normalise_url(value: object) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if parsed.scheme not in ("http", "https") or not host:
            return ""
        path = re.sub(r"/+", "/", parsed.path).rstrip("/")
        return f"{host}{path}"
    except ValueError:
        return ""


def _normalise_title(value: object) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def match_hn_story(article: dict[str, Any], stories: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match by canonical host/path first, then by an exact normalised headline."""
    article_url = _normalise_url(article.get("url"))
    article_title = _normalise_title(article.get("title"))
    for story in stories:
        story_url = _normalise_url(story.get("url"))
        if article_url and story_url == article_url:
            return story
        story_title = _normalise_title(story.get("title"))
        if article_title and story_title == article_title:
            return story
    return None
