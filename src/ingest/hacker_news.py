"""Leitura limitada de sinais públicos da API oficial do Hacker News."""

from __future__ import annotations

import re
import unicodedata
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

HN_API_BASE = "https://hacker-news.firebaseio.com/v0"
HN_STORY_LIMIT = 30
HN_TIMEOUT_SECONDS = 2.0
HN_FETCH_WORKERS = 6
logger = logging.getLogger(__name__)


def fetch_hn_stories(
    limit: int = HN_STORY_LIMIT,
    *,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Fetch a bounded slice of top stories; individual unavailable items are skipped."""
    safe_limit = max(0, min(int(limit), HN_STORY_LIMIT))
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
        valid_ids = [item_id for item_id in item_ids[:safe_limit] if isinstance(item_id, int) and item_id > 0]

        def fetch_story(item_id: int) -> tuple[dict[str, Any] | None, str | None]:
            try:
                if owns_client:
                    with httpx.Client(timeout=HN_TIMEOUT_SECONDS, follow_redirects=False) as story_client:
                        item_response = story_client.get(f"{HN_API_BASE}/item/{item_id}.json")
                else:
                    item_response = http_client.get(f"{HN_API_BASE}/item/{item_id}.json")
                item_response.raise_for_status()
                item = item_response.json()
            except (httpx.HTTPError, ValueError) as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    error = f"HTTP {exc.response.status_code}"
                else:
                    error = type(exc).__name__
                return None, error
            if (
                isinstance(item, dict)
                and item.get("type") == "story"
                and not item.get("deleted")
                and not item.get("dead")
                and isinstance(item.get("title"), str)
            ):
                return item, None
            return None, None

        if owns_client:
            with ThreadPoolExecutor(max_workers=HN_FETCH_WORKERS) as executor:
                fetched = list(executor.map(fetch_story, valid_ids))
        else:
            fetched = [fetch_story(item_id) for item_id in valid_ids]
        stories = [story for story, _error in fetched if story is not None]
        failures = [error for _story, error in fetched if error]
        if failures:
            logger.warning(
                "Hacker News: skipped %d of %d item details after errors (%s).",
                len(failures),
                len(valid_ids),
                ", ".join(sorted(set(failures))),
            )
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
        query = [
            (key, val)
            for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_")
            and key.casefold() not in {"fbclid", "gclid", "mc_cid", "mc_eid"}
        ]
        return f"{host}{path}" + (f"?{urlencode(sorted(query))}" if query else "")
    except ValueError:
        return ""


def _normalise_title(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    plain = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def match_hn_story(article: dict[str, Any], stories: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Match by canonical host/path first, then by an exact normalised headline."""
    article_url = _normalise_url(article.get("url"))
    article_title = _normalise_title(article.get("title"))
    for story in stories:
        if not isinstance(story, dict):
            continue
        story_url = _normalise_url(story.get("url"))
        if article_url and story_url == article_url:
            return story
    for story in stories:
        if not isinstance(story, dict):
            continue
        story_title = _normalise_title(story.get("title"))
        if article_title and story_title == article_title:
            return story
    return None
