from __future__ import annotations

from . import settings as base

globals().update({name: value for name, value in vars(base).items() if name.isupper()})
DATABASES = {**base.DATABASES, "default": base.DATABASES["default"].copy()}

DEBUG = True
SECRET_KEY = "test-secret-key-not-for-production"

SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_PROXY_SSL_HEADER = None
ALLAUTH_TRUSTED_PROXY_COUNT = 0
NINJA_NUM_PROXIES = 0

DATABASES["default"]["CONN_MAX_AGE"] = 0
DATABASES["default"]["OPTIONS"] = {
    k: v for k, v in DATABASES["default"]["OPTIONS"].items() if k != "pool"
}

CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
    "throttles": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"},
}

RATELIMIT_ENABLE = False
PGEYE_INGEST_RATELIMIT_ENABLED = False

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

PGEYE_DEFAULT_PLAN = "trial"
PGEYE_SIGNUP_MODE = "open"

ACCOUNT_RATE_LIMITS: dict[str, str] = {}

ACCOUNT_REAUTHENTICATION_REQUIRED = False

STRIPE_SECRET_KEY = ""
STRIPE_WEBHOOK_SECRET = ""
STRIPE_PRICE_TEAM_MONTHLY = ""
