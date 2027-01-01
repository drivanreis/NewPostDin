from src.ingest import article_extraction
from src.ingest.rss_fetcher import ExtractedArticle, FetchError


def test_step_2_extract_returns_normal_extraction(monkeypatch) -> None:
    article = ExtractedArticle(
        url="https://news.example/article",
        final_url="https://news.example/article",
        dominio="news.example",
        titulo="Article title",
        descricao="Article description",
        texto="Extracted article text",
    )
    monkeypatch.setattr(article_extraction, "extract_url", lambda url: article)

    assert article_extraction.step_2_extract(article.url) is article


def test_step_2_extract_uses_long_rss_summary_as_fallback(monkeypatch) -> None:
    error = FetchError(503, "temporarily unavailable")

    def fail_fetch(_url: str) -> ExtractedArticle:
        raise error

    monkeypatch.setattr(article_extraction, "extract_url", fail_fetch)
    summary = ("A useful RSS summary. " * 12).strip()

    article = article_extraction.step_2_extract(
        "https://www.news.example/article",
        rss_title="  RSS title  ",
        rss_summary=f"  {summary}  ",
    )

    assert article.url == "https://www.news.example/article"
    assert article.final_url == article.url
    assert article.dominio == "news.example"
    assert article.titulo == "RSS title"
    assert article.texto == summary
    assert article.descricao == summary[:300]


def test_step_2_extract_reraises_fetch_error_when_rss_summary_is_short(monkeypatch) -> None:
    error = FetchError(503, "temporarily unavailable")

    def fail_fetch(_url: str) -> ExtractedArticle:
        raise error

    monkeypatch.setattr(article_extraction, "extract_url", fail_fetch)

    try:
        article_extraction.step_2_extract(
            "https://news.example/article",
            rss_summary="Too short",
        )
    except FetchError as raised:
        assert raised is error
    else:
        raise AssertionError("Expected FetchError for short RSS summary")
