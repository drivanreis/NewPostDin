from src.ingest import ingestion_service
from src.ingest.rss_fetcher import FeedItem, FeedResult, FetchError


class FakeDatabase:
    def __init__(self, pending=None, new_flags=None) -> None:
        self.pending = pending or []
        self.new_flags = iter(new_flags or [])
        self.upserted = []
        self.scores = []

    def upsert_article(self, **kwargs) -> bool:
        self.upserted.append(kwargs)
        return next(self.new_flags, False)

    def list_pending_articles_for_scoring(self):
        return self.pending

    def set_article_viral_score(self, article_id, score, signals) -> None:
        self.scores.append((article_id, score, signals))


def test_step_1_ingest_counts_new_articles_from_feed(monkeypatch, tmp_path) -> None:
    feed_path = tmp_path / "feeds.yaml"
    feeds = [{"name": "Example", "url": "https://feed.example/rss"}]
    items = [
        FeedItem(title="First", url="https://news.example/1", source="Example"),
        FeedItem(title="Second", url="https://news.example/2", source="Example"),
    ]
    monkeypatch.setattr(ingestion_service, "load_feeds", lambda _path: feeds)
    monkeypatch.setattr(
        ingestion_service,
        "fetch_feed_with_cache",
        lambda *_args, **_kwargs: FeedResult(feed_url=feeds[0]["url"], items=items),
    )
    db = FakeDatabase(new_flags=[True, False])

    assert ingestion_service.step_1_ingest(db, feed_path, engagement_fetcher=lambda: []) == 1
    assert [row["url"] for row in db.upserted] == [item.url for item in items]


def test_step_1_ingest_continues_after_one_feed_fetch_error(monkeypatch, tmp_path) -> None:
    feed_path = tmp_path / "feeds.yaml"
    feeds = [
        {"name": "Broken", "url": "https://broken.example/rss"},
        {"name": "Healthy", "url": "https://healthy.example/rss"},
    ]
    calls = []

    def fetch(url, **_kwargs):
        calls.append(url)
        if url == feeds[0]["url"]:
            raise FetchError(503, "unavailable")
        return FeedResult(
            feed_url=url,
            items=[FeedItem(title="Recovered", url="https://news.example/ok", source="Healthy")],
        )

    monkeypatch.setattr(ingestion_service, "load_feeds", lambda _path: feeds)
    monkeypatch.setattr(ingestion_service, "fetch_feed_with_cache", fetch)
    db = FakeDatabase(new_flags=[True])

    assert ingestion_service.step_1_ingest(db, feed_path, engagement_fetcher=lambda: []) == 1
    assert calls == [feed["url"] for feed in feeds]


def test_step_1_ingest_scores_pending_articles_with_hacker_news_signals(monkeypatch, tmp_path) -> None:
    feed_path = tmp_path / "feeds.yaml"
    article = {"id": 7, "viral_signals_json": "{}", "title": "Article"}
    story = {"id": 88, "score": 42, "descendants": 9}
    db = FakeDatabase(pending=[article])
    monkeypatch.setattr(ingestion_service, "load_feeds", lambda _path: [])
    monkeypatch.setattr(ingestion_service, "match_hn_story", lambda _article, _stories: story)
    monkeypatch.setattr(ingestion_service, "calculate_viral_score", lambda _article: 73.5)

    assert ingestion_service.step_1_ingest(db, feed_path, engagement_fetcher=lambda: [story]) == 0
    assert db.scores == [
        (
            7,
            73.5,
            {"provider": "hacker_news", "hn_item_id": 88, "hn_score": 42, "hn_comments": 9},
        )
    ]
