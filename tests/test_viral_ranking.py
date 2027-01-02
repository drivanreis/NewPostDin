from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import json

import httpx
import pytest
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
    assert calculate_viral_score({**base, "hn_score": "bad", "hn_comments": None}, now=now) == calculate_viral_score(base, now=now)


def test_topic_score_uses_summary_and_does_not_match_inside_words() -> None:
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    base = {"title": "Dispatch update", "published_at": now.isoformat()}
    summary_only = {**base, "summary": "Patch para uma vulnerabilidade crítica."}

    assert calculate_viral_score(summary_only, now=now) > calculate_viral_score(base, now=now)
    assert calculate_viral_score({**base, "title": "Dispatch update"}, now=now) == calculate_viral_score(base, now=now)
    cve = {**base, "title": "CVE-2026-12345 security advisory"}
    assert calculate_viral_score(cve, now=now) > calculate_viral_score(base, now=now)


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


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf")])
def test_database_rejects_nonfinite_viral_score(tmp_path, score) -> None:
    db = Database(tmp_path / "finite.db")
    db.upsert_article("https://example.com/finite", "Finite score")
    article = db.list_articles()[0]

    with pytest.raises(ValueError, match="finito"):
        db.set_article_viral_score(article["id"], score)


def test_post_filename_lookup_exposes_article_status(tmp_path) -> None:
    db = Database(tmp_path / "article-status.db")
    db.upsert_article("https://example.com/status", "Status article")
    article = db.get_next_pending_article()
    assert article is not None
    output = tmp_path / "status.md"
    output.write_text("post", encoding="utf-8")
    db.save_post(article["id"], "Status", "Gancho", "Corpo", "ready", True, str(output))
    db.mark_article_status(article["id"], "published")

    post = db.get_post_by_filename(output.name)

    assert post is not None
    assert post["article_status"] == "published"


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


def test_scoring_queue_includes_all_pending_articles_and_summaries(tmp_path) -> None:
    db = Database(tmp_path / "large-queue.db")
    for index in range(205):
        db.upsert_article(
            f"https://example.com/{index}",
            f"Article {index}",
            summary=f"Résumé {index}",
            published_at="2026-12-21T00:00:00+00:00",
        )

    pending = db.list_pending_articles_for_scoring()

    assert len(pending) == 205
    assert pending[0]["summary"] == "Résumé 204"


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


def test_hn_matching_prefers_any_exact_url_and_keeps_meaningful_query() -> None:
    title_match = {"id": 1, "title": "Segurança crítica", "url": "https://other.example/story"}
    url_match = {"id": 2, "title": "Different", "url": "https://news.example/item?id=2&utm_source=hn"}

    assert match_hn_story(
        {"title": "Segurança crítica", "url": "http://news.example/item?utm_campaign=x&id=2"},
        [title_match, url_match],
    ) == url_match
    assert match_hn_story(
        {"title": "Not the same title", "url": "https://news.example/item?id=1"},
        [url_match],
    ) is None


def test_step_one_persists_hn_signals(monkeypatch, tmp_path) -> None:
    import src.pipeline as pipeline
    import src.ingest.ingestion_service as ingestion_service

    feeds_path = tmp_path / "feeds.yaml"
    feeds_path.write_text(
        'feeds:\n  - name: Test\n    url: https://feed.example/rss.xml\n    enabled: true\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        ingestion_service,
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


def test_step_one_preserves_social_signals_when_hn_is_unavailable(monkeypatch, tmp_path) -> None:
    import src.pipeline as pipeline

    feeds_path = tmp_path / "empty-feeds.yaml"
    feeds_path.write_text("feeds: []\n", encoding="utf-8")
    db = Database(tmp_path / "offline-hn.db")
    db.upsert_article(
        "https://news.example/security",
        "Critical vulnerability patched",
        summary="Security advisory",
        published_at="2026-12-21T10:00:00+00:00",
    )
    article = db.list_pending_articles_for_scoring()[0]
    db.set_article_viral_score(
        article["id"], 52.0,
        {"provider": "hacker_news", "hn_item_id": 99, "hn_score": 45, "hn_comments": 8},
    )

    def offline_fetcher():
        raise RuntimeError("offline")

    pipeline.step_1_ingest(db, feeds_path, engagement_fetcher=offline_fetcher)

    updated = db.list_pending_articles_for_scoring()[0]
    signals = json.loads(updated["viral_signals_json"])
    assert signals["hn_item_id"] == 99
    assert signals["hn_score"] == 45
    assert signals["hn_comments"] == 8


def test_run_pipeline_generates_only_top_n_pending_articles(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    import src.pipeline as pipeline
    from src.ingest.rss_fetcher import ExtractedArticle

    db = Database(tmp_path / "top-n.db")
    for name, score in (("low", 10), ("high", 90), ("middle", 50)):
        db.upsert_article(f"https://example.com/{name}", name, published_at="2026-12-21T00:00:00+00:00")
        row = next(article for article in db.list_articles(limit=20) if article["title"] == name)
        db.set_article_viral_score(row["id"], score, {})

    monkeypatch.setattr(pipeline, "run_all_healthchecks", lambda: None)
    monkeypatch.setattr(pipeline, "Database", lambda: db)
    monkeypatch.setattr(pipeline, "step_1_ingest", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(
        pipeline,
        "step_2_extract",
        lambda url, **_kwargs: ExtractedArticle(
            url=url,
            final_url=url,
            dominio="example.com",
            titulo=url.rsplit("/", 1)[-1],
            descricao="summary",
            texto="article text",
        ),
    )
    monkeypatch.setattr(pipeline, "evaluate_article_filter", lambda *_args: SimpleNamespace(approved=True, reason="test"))
    monkeypatch.setattr(pipeline, "step_3_generate", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(pipeline, "step_4_validate", lambda draft, **_kwargs: (draft, [], object()))
    generated: list[str] = []

    def fake_export(database, article_id, *_args):
        row = next(article for article in database.list_pending_articles_for_scoring() if article["id"] == article_id)
        generated.append(row["title"])
        path = tmp_path / f"{row['title']}.md"
        path.write_text("post", encoding="utf-8")
        database.mark_article_status(article_id, "processed")
        return path

    sent: list[str] = []
    monkeypatch.setattr(pipeline, "step_5_export", fake_export)
    monkeypatch.setattr(pipeline, "send_post_for_async_review", lambda path, **_kwargs: (sent.append(path.stem) or 1, "chat"))

    result = pipeline.run_pipeline(top_n=2)

    assert result is not None
    assert generated == ["high", "middle"]
    assert sent == ["high", "middle"]
