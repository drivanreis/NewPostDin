"""Ingestão de feeds RSS e extração segura de artigos."""

from .rss_fetcher import (
    ExtractedArticle,
    FeedItem,
    FeedResult,
    FetchError,
    extract_url,
    fetch_feed_with_cache,
    is_blocked_host,
)

__all__ = [
    "ExtractedArticle",
    "FeedItem",
    "FeedResult",
    "FetchError",
    "extract_url",
    "fetch_feed_with_cache",
    "is_blocked_host",
]
