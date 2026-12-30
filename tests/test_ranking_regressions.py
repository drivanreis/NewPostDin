"""Regressões funcionais de migração combinada, desempate e limites de viral_score."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.db.database import Database
from src.ingest.viral_ranking import calculate_viral_score


def test_articles_legacy_migration_adds_dedup_and_ranking_columns_and_indexes(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy-combined.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL UNIQUE,
                url_hash TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                published_at TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            INSERT INTO articles (url, url_hash, title, source, summary, published_at)
            VALUES ('https://example.com/legacy', 'legacy-hash', 'Artigo legado', 'RSS', 'Resumo', '2026-12-20T00:00:00+00:00')
            """
        )

    db = Database(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(articles)")}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(articles)")}

    assert {
        "canonical_url_hash",
        "title_hash",
        "viral_score",
        "viral_signals_json",
        "viral_score_updated_at",
    } <= columns
    assert {"idx_articles_canonical_url_hash", "idx_articles_title_hash"} <= indexes

    pending = db.get_next_pending_article()
    assert pending is not None
    assert pending["title"] == "Artigo legado"
    assert pending["viral_score"] == 0.0
    assert pending["canonical_url_hash"] == ""
    assert pending["title_hash"] == ""


def test_pending_articles_tiebreak_prefers_highest_id_desc(tmp_path: Path) -> None:
    db = Database(tmp_path / "tiebreak.db")
    db.upsert_article("https://example.com/a1", "Primeiro artigo", published_at="2026-12-21T00:00:00+00:00")
    db.upsert_article("https://example.com/a2", "Segundo artigo", published_at="2026-12-21T00:00:00+00:00")
    db.upsert_article("https://example.com/a3", "Terceiro artigo", published_at="2026-12-21T00:00:00+00:00")

    by_title = {row["title"]: int(row["id"]) for row in db.list_articles(limit=10)}
    db.set_article_viral_score(by_title["Primeiro artigo"], 65.0)
    db.set_article_viral_score(by_title["Segundo artigo"], 40.0)
    db.set_article_viral_score(by_title["Terceiro artigo"], 65.0)

    first_pick = db.get_next_pending_article()
    assert first_pick is not None
    assert int(first_pick["id"]) == by_title["Terceiro artigo"]

    listed = db.list_articles(limit=10)
    assert [int(row["id"]) for row in listed] == [
        by_title["Terceiro artigo"],
        by_title["Primeiro artigo"],
        by_title["Segundo artigo"],
    ]

    db.mark_article_status(by_title["Terceiro artigo"], "processed")
    second_pick = db.get_next_pending_article()
    assert second_pick is not None
    assert int(second_pick["id"]) == by_title["Primeiro artigo"]


@pytest.mark.parametrize(
    ("raw_score", "expected_score"),
    [
        (-50.0, 0.0),
        (-0.01, 0.0),
        (0.0, 0.0),
        (100.0, 100.0),
        (100.01, 100.0),
        (999.9, 100.0),
    ],
)
def test_database_clamps_viral_score_to_valid_bounds(
    tmp_path: Path,
    raw_score: float,
    expected_score: float,
) -> None:
    db = Database(tmp_path / "bounds.db")
    db.upsert_article("https://example.com/bounded", "Artigo com limite")
    article_id = int(db.list_articles(limit=1)[0]["id"])

    db.set_article_viral_score(article_id, raw_score)
    stored = db.get_next_pending_article()

    assert stored is not None
    assert stored["viral_score"] == expected_score


@pytest.mark.parametrize("invalid_score", [float("nan"), float("inf"), float("-inf")])
def test_database_rejects_non_finite_viral_score(tmp_path: Path, invalid_score: float) -> None:
    db = Database(tmp_path / "nonfinite.db")
    db.upsert_article("https://example.com/nonfinite", "Artigo não finito")
    article_id = int(db.list_articles(limit=1)[0]["id"])

    with pytest.raises(ValueError, match="finito"):
        db.set_article_viral_score(article_id, invalid_score)


def test_calculate_viral_score_stays_bounded_with_extreme_inputs() -> None:
    now = datetime(2026, 12, 21, tzinfo=timezone.utc)
    extreme_article = {
        "title": "Cybersecurity zero-day ransomware breach CVE-2026-9999",
        "summary": "Critical vulnerability and exploit patch advisory",
        "published_at": (now + timedelta(days=3)).isoformat(),
        "hn_score": 10**9,
        "hn_comments": 10**9,
    }

    score = calculate_viral_score(extreme_article, now=now)
    assert 0.0 <= score <= 100.0
