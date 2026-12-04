"""Notification backends. Importing this package registers all of them."""

from __future__ import annotations

from importlib import import_module

from .base import (
    REGISTRY,
    ChannelConfigError,
    Message,
    NotificationBackend,
    get_backend,
    org_backends,
    post_json,
    register,
    validate_url,
)

for module in (
    "discord",
    "email",
    "pagerduty",
    "slack",
):
    import_module(f".{module}", __name__)


__all__ = [
    "REGISTRY",
    "ChannelConfigError",
    "Message",
    "NotificationBackend",
    "get_backend",
    "org_backends",
    "post_json",
    "register",
    "validate_url",
]
