from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import json

import httpx
from src.db.database import Database
from src.ingest.hacker_news import fetch_hn_stories, match_hn_story
from src.ingest.rss_fetcher import FeedItem, FeedResult
from src.ingest.viral_ranking import calculate_viral_score


def test_viral_score_is_bounded_and_rewards_security_topics() -> None:
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    relevant = {
        "title": "Zero-day vulnerability in firewall gets emergency patch",
        "published_at": now.isoformat(),
    }
    generic = {"title": "Company announces new product", "published_at": now.isoformat()}

    assert 0 <= calculate_viral_score(relevant, now=now) <= 100
    assert calculate_viral_score(relevant, now=now) > calculate_viral_score(generic, now=now)


def test_viral_score_decays_with_age() -> None:
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    recent = {"title": "Ransomware incident response", "published_at": now.isoformat()}
    old = {
        "title": "Ransomware incident response",
        "published_at": (now - timedelta(days=7)).isoformat(),
    }

    assert calculate_viral_score(recent, now=now) > calculate_viral_score(old, now=now)


def test_viral_score_rewards_external_social_proof() -> None:
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    base = {"title": "CVE-2026-12345 security advisory", "published_at": now.isoformat()}
    popular = {**base, "hn_score": 500, "hn_comments": 200}

    assert calculate_viral_score(popular, now=now) > calculate_viral_score(base, now=now)
    assert calculate_viral_score({**base, "hn_score": -2}, now=now) == calculate_viral_score(base, now=now)


def test_database_persists_score_and_orders_pending_articles(tmp_path) -> None:
    db = Database(tmp_path / "ranking.db")
    db.upsert_article("https://example.com/old", "Older", published_at="2026-12-01T00:00:00+00:00")
    db.upsert_article("https://example.com/top", "Top", published_at="2026-12-02T00:00:00+00:00")
    initial = db.list_articles()
    top, older = initial[0], initial[1]

    db.set_article_viral_score(int(older["id"]), 22.5, {"hn_score": 2})
    db.set_article_viral_score(int(top["id"]), 81.25, {"hn_score": 40, "hn_comments": 8})

    assert db.get_next_pending_article()["id"] == top["id"]
    ranked = db.list_articles()
    assert [article["id"] for article in ranked] == [top["id"], older["id"]]
    assert ranked[0]["viral_score"] == 81.25
    assert json.loads(ranked[0]["viral_signals_json"]) == {"hn_score": 40, "hn_comments": 8}
    assert ranked[0]["viral_score_updated_at"]


def test_database_migrates_existing_articles_table(tmp_path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                url_hash TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )"""
        )
    Database(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(articles)")}
    assert {"viral_score", "viral_signals_json", "viral_score_updated_at"} <= columns


def test_hn_fetch_is_bounded_and_skips_unavailable_items() -> None:
    class Response:
        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            return None

        def json(self):
            return self.value

    class Client:
        def __init__(self):
            self.urls = []

        def get(self, url):
            self.urls.append(url)
            if url.endswith("topstories.json"):
                return Response([10, 11, 12])
            if url.endswith("/10.json"):
                return Response({"id": 10, "type": "story", "title": "CVE alert", "score": 20})
            if url.endswith("/11.json"):
                raise httpx.ConnectError("item missing")
            return Response({"id": 12, "type": "story", "title": "Removed", "dead": True})

    client = Client()
    stories = fetch_hn_stories(limit=3, client=client)

    assert [story["id"] for story in stories] == [10]
    assert len(client.urls) == 4


def test_hn_story_matches_normalized_url_or_exact_title() -> None:
    story = {"id": 42, "title": "Critical CVE patch released", "url": "https://www.example.com/security/"}
    assert match_hn_story({"url": "http://example.com/security", "title": "Different"}, [story]) == story
    assert match_hn_story({"url": "https://other.example/article", "title": "Critical CVE patch released!"}, [story]) == story
    assert match_hn_story({"url": "https://other.example/article", "title": "Almost same"}, [story]) is None


def test_step_one_persists_hn_signals(monkeypatch, tmp_path) -> None:
    import src.pipeline as pipeline

    feeds_path = tmp_path / "feeds.yaml"
    feeds_path.write_text(
        'feeds:\n  - name: Test\n    url: https://feed.example/rss.xml\n    enabled: true\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        pipeline,
        "fetch_feed_with_cache",
        lambda *args, **kwargs: FeedResult(
            feed_url="https://feed.example/rss.xml",
            items=[
                FeedItem(
                    title="Critical firewall vulnerability patched",
                    url="https://news.example/security/advisory",
                    published_at="2026-12-21T10:00:00+00:00",
                )
            ],
        ),
    )
    db = Database(tmp_path / "pipeline.db")
    story = {
        "id": 77,
        "type": "story",
        "title": "HN story title",
        "url": "https://news.example/security/advisory",
        "score": 60,
        "descendants": 12,
    }

    assert pipeline.step_1_ingest(db, feeds_path, engagement_fetcher=lambda: [story]) == 1

    article = db.list_articles()[0]
    assert article["viral_score"] > 0
    assert json.loads(article["viral_signals_json"]) == {
        "provider": "hacker_news",
        "hn_item_id": 77,
        "hn_score": 60,
        "hn_comments": 12,
    }
