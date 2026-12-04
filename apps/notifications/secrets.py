from __future__ import annotations

import base64
import hashlib
import json
import logging
from collections.abc import Mapping

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

log = logging.getLogger("pgeye.notifications")

_PREFIX = "enc:v1:"
_warned = False


def _fernet() -> Fernet | None:
    """Derive the credential encryption key from the configured secret."""
    global _warned
    key = getattr(settings, "PGEYE_SECRETS_KEY", "") or ""
    if not key:
        if not _warned:
            log.warning(
                "PGEYE_SECRETS_KEY is not set; notification channel credentials will be "
                "stored in plaintext. Set it before configuring channels in production."
            )
            _warned = True
        return None
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_config(config: Mapping[str, object]) -> dict[str, object]:
    """Return the config with secret-marked values encrypted.

    Only the values a backend flags as secret are encrypted; the rest stay
    readable so the admin list can show e.g. which channel points where.
    """
    fernet = _fernet()
    if fernet is None:
        return dict(config)
    return {"__enc__": _PREFIX + fernet.encrypt(json.dumps(config).encode()).decode()}


def decrypt_config(stored: dict[str, object]) -> dict[str, object]:
    """Inverse of :func:`encrypt_config`, tolerant of plaintext rows.

    A row written while no key was configured stays readable after one is set,
    so enabling encryption is not a breaking change for existing channels.
    """
    if not isinstance(stored, dict):
        return {}
    blob = stored.get("__enc__")
    if not blob:
        return stored
    fernet = _fernet()
    if fernet is None:
        log.error("Channel config is encrypted but PGEYE_SECRETS_KEY is not set.")
        return {}
    try:
        raw = fernet.decrypt(str(blob).removeprefix(_PREFIX).encode())
    except InvalidToken:
        log.error("Channel config could not be decrypted; PGEYE_SECRETS_KEY may have changed.")
        return {}
    return json.loads(raw.decode())


def redact(config: dict[str, object], secret_fields: set[str]) -> dict[str, object]:
    """Config safe to return over the API: secrets replaced by a marker.

    The UI shows the marker and only submits a field when the user retypes it,
    so an edit that touches the name never round-trips the credential.
    """
    return {
        key: ("••••••••" if key in secret_fields and value else value)
        for key, value in config.items()
    }


REDACTED = "••••••••"
