"""Shared encoding and timing conventions for sampled observations."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from urllib.parse import quote


def scope(*parts: str) -> str:
    """Encode a resource path as one opaque annotation filter."""
    return "/".join(quote(part, safe="") for part in parts)


def identity_key(*parts: str) -> str:
    """Give a composite producer identity a stable, bounded storage key."""
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def observed_time(
    reported: dt.datetime, previous: dt.datetime, sampled: dt.datetime
) -> tuple[dt.datetime, dict[str, str]]:
    """Use the reported time when it falls between reads, otherwise preserve the uncertainty."""
    if previous < reported <= sampled:
        return reported, {}
    return sampled, {"observed_after": previous.isoformat(), "reported_at": reported.isoformat()}
