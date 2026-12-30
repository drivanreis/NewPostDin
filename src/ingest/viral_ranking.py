"""Pontuação editorial determinística para priorizar artigos técnicos."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

SCORE_MAX = 100.0
RECENCY_WEIGHT = 40.0
TOPIC_WEIGHT = 35.0
SOCIAL_WEIGHT = 25.0
RECENCY_HALF_LIFE_HOURS = 72.0

_TOPIC_GROUPS = (
    ("cybersecurity", "ciberseguranca", "information security", "seguranca da informacao"),
    ("vulnerability", "vulnerabilidade", "zero-day", "zero day", "cve-"),
    ("ransomware", "malware", "phishing", "botnet", "exploit"),
    ("patch", "breach", "data leak", "vazamento", "incident response", "ameaca"),
)


def _normalise_text(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _parse_datetime(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(raw)
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _recency_score(article: dict[str, Any], now: datetime) -> float:
    published = _parse_datetime(article.get("published_at"))
    if published is None:
        published = _parse_datetime(article.get("created_at"))
    if published is None:
        return 0.0
    age_hours = max(0.0, (now - published).total_seconds() / 3600.0)
    return RECENCY_WEIGHT * math.exp(-math.log(2.0) * age_hours / RECENCY_HALF_LIFE_HOURS)


def _topic_score(article: dict[str, Any]) -> float:
    text = _normalise_text(f"{article.get('title', '')} {article.get('summary', '')}")
    matched_groups = 0
    for group in _TOPIC_GROUPS:
        if any(
            re.search(
                rf"(?<![a-z0-9]){re.escape(term)}"
                + ("" if term.endswith("-") else r"(?![a-z0-9])"),
                text,
            )
            for term in group
        ):
            matched_groups += 1
    return TOPIC_WEIGHT * matched_groups / len(_TOPIC_GROUPS)


def _nonnegative_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _social_score(article: dict[str, Any]) -> float:
    points = _nonnegative_int(article.get("hn_score", 0))
    comments = _nonnegative_int(article.get("hn_comments", 0))
    engagement = points + comments * 0.5
    # Log scaling prevents a few viral stories from erasing all other signals.
    return SOCIAL_WEIGHT * min(1.0, math.log1p(engagement) / math.log1p(1000.0))


def calculate_viral_score(
    article: dict[str, Any],
    *,
    now: datetime | None = None,
) -> float:
    """Return a stable 0–100 score from recency, security relevance and HN activity."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    total = _recency_score(article, current) + _topic_score(article) + _social_score(article)
    return round(max(0.0, min(SCORE_MAX, total)), 2)
