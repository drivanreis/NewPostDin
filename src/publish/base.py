"""Contracts and result types shared by social-network publishers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class PublishResult:
    """Receipt returned by a successful publisher."""

    platform: str
    post_id: str


class PublisherError(RuntimeError):
    """Safe, user-facing publication failure for one platform."""

    def __init__(self, platform: str, message: str) -> None:
        super().__init__(message)
        self.platform = platform


class BasePublisher(ABC):
    """Channel adapter that formats and publishes one piece of content."""

    platform: str

    @abstractmethod
    def format_content(self, text: str) -> str:
        """Return text formatted for this platform."""

    @abstractmethod
    def publish(self, text: str) -> PublishResult:
        """Format and publish content, returning the platform receipt."""
