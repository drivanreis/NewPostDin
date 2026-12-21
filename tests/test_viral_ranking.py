from __future__ import annotations

from datetime import datetime, timedelta, timezone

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
