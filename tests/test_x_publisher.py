from __future__ import annotations

from src.publish.linkedin_client import escape_linkedin_commentary
from src.publish.x_client import XPublisher, sanitize_x_content


def test_x_sanitizer_removes_urls_and_keeps_single_source_name() -> None:
    raw = "Análise técnica disponível.\nFonte: G1 - https://g1.globo.com/tecnologia/noticia"

    cleaned = sanitize_x_content(raw)

    assert cleaned == "Análise técnica disponível.\nFonte: G1"
    assert "https://" not in cleaned
    assert "g1.globo.com" not in cleaned
    assert "G1" in cleaned


def test_x_sanitizer_keeps_multiple_markdown_sources_without_orphan_punctuation() -> None:
    raw = (
        "Resumo do incidente.\n"
        "Fontes:\n"
        "- [G1](https://g1.globo.com/noticia) -\n"
        "- Reuters: www.reuters.com/world/report\n"
        "- Ars Technica (arstechnica.com/security/story)"
    )

    cleaned = sanitize_x_content(raw)

    assert cleaned == "Resumo do incidente.\nFontes: G1\nFontes: Reuters\nFontes: Ars Technica"
    assert not any(token in cleaned.lower() for token in ("http://", "https://", "www.", ".com"))
    assert not any(line.endswith(("-", ":", "(", ")")) for line in cleaned.splitlines())


def test_x_sanitizer_removes_bare_domains_and_x_limit_is_after_sanitizing() -> None:
    publisher = XPublisher(access_token_provider=lambda: "fake-oauth-access-token")
    text = "T" * 280 + " https://example.com/path " + " conclusão"

    cleaned = publisher.format_content(text)

    assert len(cleaned) <= 280
    assert "example.com" not in cleaned
    assert cleaned.endswith("…")


def test_x_publish_posts_sanitized_payload_using_oauth_bearer(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeResponse:
        status_code = 201

        def json(self) -> dict:
            return {"data": {"id": "tweet-123"}}

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            assert timeout > 0

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, url: str, headers: dict, json: dict) -> FakeResponse:
            calls.append({"url": url, "headers": headers, "json": json})
            return FakeResponse()

    monkeypatch.setattr("src.publish.x_client.httpx.Client", FakeClient)
    result = XPublisher(access_token_provider=lambda: "fake-oauth-access-token").publish(
        "Post técnico. Fonte: G1 - https://g1.globo.com/a"
    )

    assert result.platform == "x"
    assert result.post_id == "tweet-123"
    assert calls[0]["url"] == "https://api.x.com/2/tweets"
    assert calls[0]["headers"]["Authorization"] == "Bearer fake-oauth-access-token"
    assert calls[0]["json"] == {"text": "Post técnico.\nFonte: G1"}


def test_x_sanitization_is_not_applied_to_linkedin() -> None:
    linkedin_text = "Fonte: G1 - https://g1.globo.com/noticia"

    assert escape_linkedin_commentary(linkedin_text) == linkedin_text
