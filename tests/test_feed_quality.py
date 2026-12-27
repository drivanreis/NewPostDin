"""Testes de qualidade de dados: normalização de URLs, deduplicação de feeds/artigos e higiene."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from src.db.database import Database, DuplicateFeedError
from src.ingest.rss_fetcher import (
    hash_normalized_title,
    normalize_article_url,
    normalize_feed_category,
    normalize_feed_url,
)
from src.web.services import FeedEntry, list_feeds, save_feeds

ROOT_DIR = Path(__file__).resolve().parents[1]


def test_normalize_feed_url_padroniza_www_barra_case_e_tracking() -> None:
    expected = "https://darkreading.com/rss.xml"
    assert normalize_feed_url("https://darkreading.com/rss.xml") == expected
    assert normalize_feed_url("https://www.darkreading.com/rss.xml") == expected
    assert normalize_feed_url("HTTPS://WWW.DarkReading.com/rss.xml/?utm_source=rss&fbclid=123#top") == expected
    assert normalize_feed_url("https://www.securityweek.com/feed/") == "https://securityweek.com/feed"
    assert normalize_feed_url("https://example.com/feed?page=2&utm_medium=social") == "https://example.com/feed?page=2"


def test_normalize_feed_category_unifica_taxonomia() -> None:
    assert normalize_feed_category("seginfo") == "seginfo"
    assert normalize_feed_category("Cybersecurity") == "seginfo"
    assert normalize_feed_category("Cyber Security") == "seginfo"
    assert normalize_feed_category("InfoSec") == "seginfo"
    assert normalize_feed_category("Tecnologia") == "tecnologia"
    assert normalize_feed_category("") == "geral"


def test_database_feeds_unique_constraint_bloqueia_duplicata_normalizada(tmp_path: Path) -> None:
    db = Database(tmp_path / "feeds.db")
    db.upsert_feed("Dark Reading", "https://darkreading.com/rss.xml", category="seginfo")

    try:
        db.upsert_feed("Dark Reading WWW", "https://www.darkreading.com/rss.xml/?utm_source=x", category="Cybersecurity")
    except DuplicateFeedError:
        pass
    else:
        raise AssertionError("Expected DuplicateFeedError for duplicate normalized feed URL")

    with sqlite3.connect(db.db_path) as conn:
        indexes = conn.execute("PRAGMA index_list(feeds)").fetchall()
        assert any(int(row[2]) == 1 for row in indexes)


def test_save_feeds_deduplica_por_url_normalizada_e_sincroniza_sqlite(tmp_path: Path) -> None:
    feeds_yaml = tmp_path / "feeds.yaml"
    db = Database(tmp_path / "sync.db")
    entries = [
        FeedEntry(name="Dark Reading", url="https://darkreading.com/rss.xml", category="seginfo"),
        FeedEntry(name="Dark Reading Alt", url="https://www.darkreading.com/rss.xml/", category="Cybersecurity"),
    ]

    try:
        save_feeds(entries, feeds_path=feeds_yaml, db=db)
    except DuplicateFeedError:
        pass
    else:
        raise AssertionError("save_feeds must reject duplicate normalized URLs")

    saved = save_feeds(
        [FeedEntry(name="SecurityWeek", url="https://www.securityweek.com/feed/", category="Cybersecurity")],
        feeds_path=feeds_yaml,
        db=db,
    )
    assert len(saved) == 1
    assert saved[0].url == "https://securityweek.com/feed"
    assert saved[0].category == "seginfo"


def test_articles_deduplicacao_por_url_canonica_e_hash_de_titulo(tmp_path: Path) -> None:
    db = Database(tmp_path / "articles.db")

    first = db.upsert_article(
        url="https://www.portal-a.com/noticia-critica/?utm_source=rss&utm_campaign=daily",
        title="Falha crítica no kernel Linux exige atualização imediata!",
        source="Portal A",
    )
    assert first is True

    same_article_tracking = db.upsert_article(
        url="https://portal-a.com/noticia-critica",
        title="Outro título qualquer",
        source="Portal A",
    )
    assert same_article_tracking is False

    same_news_other_portal = db.upsert_article(
        url="https://portal-b.com/copia-da-noticia",
        title="Falha critica no kernel Linux exige atualizacao imediata",
        source="Portal B",
    )
    assert same_news_other_portal is False

    assert normalize_article_url("https://www.a.com/x/?utm_medium=email&id=42") == "https://a.com/x?id=42"
    assert hash_normalized_title("CVE-2026: Patch!") == hash_normalized_title("cve 2026 patch")


def test_config_feeds_yaml_higienizado() -> None:
    feeds = list_feeds(ROOT_DIR / "config" / "feeds.yaml")
    urls = [normalize_feed_url(f.url) for f in feeds]

    assert len(urls) == len(set(urls)), "config/feeds.yaml não deve conter URLs normalizadas duplicadas"
    assert all("threatpost.com" not in u for u in urls), "Feeds descontinuados devem ser removidos"
    assert all(f.category in {"seginfo", "tecnologia"} for f in feeds)


def test_endpoints_feeds_retornam_409_conflict_para_duplicata(monkeypatch, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    import src.web.app as web_app
    import src.web.services as svc

    feeds_yaml = tmp_path / "feeds.yaml"
    db = Database(tmp_path / "api_feeds.db")
    monkeypatch.delenv("APP_REQUIRE_AUTH", raising=False)
    monkeypatch.setattr(svc, "FEEDS_PATH", feeds_yaml)
    monkeypatch.setattr(svc, "Database", lambda: db)
    monkeypatch.setattr(web_app, "list_feeds", lambda: svc.list_feeds(feeds_yaml))
    monkeypatch.setattr(
        web_app,
        "save_feeds",
        lambda entries: svc.save_feeds(entries, feeds_path=feeds_yaml, db=db),
    )

    with TestClient(web_app.app) as api_client:
        created = api_client.post(
            "/api/feeds",
            json={
                "name": "Dark Reading",
                "url": "https://darkreading.com/rss.xml",
                "category": "seginfo",
                "enabled": True,
            },
        )
        assert created.status_code == 200

        dup_post = api_client.post(
            "/api/feeds",
            json={
                "name": "Dark Reading WWW",
                "url": "https://www.darkreading.com/rss.xml/?utm_source=test",
                "category": "Cybersecurity",
                "enabled": True,
            },
        )
        assert dup_post.status_code == 409
        assert "duplicado" in dup_post.json()["detail"].lower()

        dup_put = api_client.put(
            "/api/feeds",
            json={
                "feeds": [
                    {
                        "name": "Dark Reading",
                        "url": "https://darkreading.com/rss.xml",
                        "category": "seginfo",
                        "enabled": True,
                    },
                    {
                        "name": "Dark Reading WWW",
                        "url": "https://www.darkreading.com/rss.xml/",
                        "category": "Cybersecurity",
                        "enabled": True,
                    },
                ]
            },
        )
        assert dup_put.status_code == 409
        assert "duplicado" in dup_put.json()["detail"].lower()
