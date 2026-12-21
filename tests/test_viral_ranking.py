from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import json

from src.db.database import Database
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
