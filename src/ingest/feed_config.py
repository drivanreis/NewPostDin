"""Leitura da configuração de feeds RSS habilitados."""

from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT_DIR = Path(__file__).resolve().parents[2]
STATE_DIR = Path(os.getenv("NEWPOSTDIN_STATE_DIR") or ROOT_DIR)
FEEDS_PATH = STATE_DIR / "config" / "feeds.yaml"


def load_feeds(feeds_path: Path = FEEDS_PATH) -> list[dict[str, str]]:
    """Carrega feeds habilitados de `config/feeds.yaml`."""
    data = yaml.safe_load(feeds_path.read_text(encoding="utf-8")) or {}
    return [feed for feed in data.get("feeds", []) if feed.get("enabled", True)]
