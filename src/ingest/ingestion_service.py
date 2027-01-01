"""Coordenação da ingestão RSS e enriquecimento de artigos pendentes."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from src.db.database import Database
from src.ingest.feed_config import FEEDS_PATH, load_feeds
from src.ingest.hacker_news import fetch_hn_stories, match_hn_story
from src.ingest.rss_fetcher import FetchError, fetch_feed_with_cache
from src.ingest.viral_ranking import calculate_viral_score

logger = logging.getLogger("src.pipeline")


def step_1_ingest(
    db: Database,
    feeds_path: Path = FEEDS_PATH,
    *,
    engagement_fetcher=fetch_hn_stories,
) -> int:
    """Passo 1: ingere feeds RSS habilitados e salva URLs inéditas no SQLite."""
    feeds = load_feeds(feeds_path)
    logger.info("Passo 1: carregado(s) %d feed(s) habilitado(s) de %s.", len(feeds), feeds_path)
    novos = 0
    total_itens = 0
    for feed in feeds:
        try:
            result = fetch_feed_with_cache(feed["url"], source_name=feed.get("name", ""))
        except FetchError as exc:
            logger.warning("Falha ao buscar feed %s: %s", feed["url"], exc)
            continue
        total_itens += len(result.items)
        for item in result.items:
            if db.upsert_article(
                url=item.url,
                title=item.title,
                source=item.source,
                summary=item.summary,
                published_at=item.published_at,
            ):
                novos += 1
    articles = db.list_pending_articles_for_scoring()
    if articles:
        try:
            hn_stories = engagement_fetcher()
        except Exception as exc:
            logger.warning("Falha ao buscar sinais públicos do Hacker News: %s", exc)
            hn_stories = []
        for article in articles:
            story = match_hn_story(article, hn_stories)
            try:
                prior_signals = json.loads(article.get("viral_signals_json") or "{}")
            except (TypeError, ValueError):
                prior_signals = {}
            if not isinstance(prior_signals, dict):
                prior_signals = {}
            signals = {**prior_signals, "provider": "hacker_news"}
            if story is not None:
                try:
                    hn_score = max(0, int(story.get("score", 0) or 0))
                except (TypeError, ValueError, OverflowError):
                    hn_score = 0
                try:
                    hn_comments = max(0, int(story.get("descendants", 0) or 0))
                except (TypeError, ValueError, OverflowError):
                    hn_comments = 0
                signals.update(
                    hn_item_id=story.get("id"),
                    hn_score=hn_score,
                    hn_comments=hn_comments,
                )
            score = calculate_viral_score({**article, **signals})
            db.set_article_viral_score(int(article["id"]), score, signals)
    logger.info("Passo 1 concluído: %d item(ns) lido(s), %d artigo(s) inédito(s) gravado(s) no SQLite.", total_itens, novos)
    return novos
