"""Extração de artigos e fallback local para resumos de feeds RSS."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from src.ingest.rss_fetcher import ExtractedArticle, FetchError, extract_url

logger = logging.getLogger("src.pipeline")
RSS_FALLBACK_MIN_CHARS = 200


def step_2_extract(
    article_url: str,
    rss_title: str = "",
    rss_summary: str = "",
) -> ExtractedArticle:
    """Passo 2: extrai texto limpo da URL com anti-SSRF e fallback para resumo do RSS."""
    try:
        return extract_url(article_url)
    except FetchError as exc:
        summary_clean = rss_summary.strip()
        if len(summary_clean) >= RSS_FALLBACK_MIN_CHARS:
            logger.warning(
                "Falha ao baixar %s (%s). Usando texto do RSS como fallback (%d caracteres).",
                article_url,
                exc,
                len(summary_clean),
            )
            dominio = (urlparse(article_url).hostname or "").removeprefix("www.")
            return ExtractedArticle(
                url=article_url,
                final_url=article_url,
                dominio=dominio,
                titulo=rss_title.strip(),
                descricao=summary_clean[:300],
                texto=summary_clean,
            )
        raise
