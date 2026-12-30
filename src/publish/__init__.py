"""Adapters for supported social publishing channels."""

from .base import BasePublisher, PublishResult, PublisherError
from .bluesky_client import BlueskyPublisher
from .linkedin_client import (
    LinkedInPublisher,
    LinkedInError,
    escape_linkedin_commentary,
    get_person_urn,
    get_userinfo,
    publish_post,
)

__all__ = [
    "BasePublisher",
    "BlueskyPublisher",
    "LinkedInPublisher",
    "PublishResult",
    "PublisherError",
    "LinkedInError",
    "escape_linkedin_commentary",
    "get_person_urn",
    "get_userinfo",
    "publish_post",
]
