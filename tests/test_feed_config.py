from pathlib import Path

from src.ingest.feed_config import load_feeds


def test_load_feeds_keeps_enabled_entries_and_defaults_missing_enabled_to_true(
    tmp_path: Path,
) -> None:
    feeds_path = tmp_path / "feeds.yaml"
    feeds_path.write_text(
        "feeds:\n"
        "  - name: Enabled\n"
        "    url: https://enabled.example/rss\n"
        "    enabled: true\n"
        "  - name: Disabled\n"
        "    url: https://disabled.example/rss\n"
        "    enabled: false\n"
        "  - name: Default enabled\n"
        "    url: https://default.example/rss\n",
        encoding="utf-8",
    )

    assert load_feeds(feeds_path) == [
        {"name": "Enabled", "url": "https://enabled.example/rss", "enabled": True},
        {"name": "Default enabled", "url": "https://default.example/rss"},
    ]
