from __future__ import annotations

import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, TypedDict
from urllib.parse import urlparse

import django_stubs_ext
from dotenv import load_dotenv
from pydantic import Field, HttpUrl, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

if TYPE_CHECKING:
    from wsgiref.headers import Headers

django_stubs_ext.monkeypatch()

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Settings(BaseSettings):
    """Typed, validated configuration.

    PGEYE_-prefixed env vars map to the like-named fields; the standard Django
    email vars and DATABASE_URL keep their conventional unprefixed names via
    ``validation_alias``.
    """

    model_config = SettingsConfigDict(
        env_prefix="PGEYE_",
        case_sensitive=False,
        extra="ignore",
    )

    SECRET_KEY: str | None = None
    DEBUG: bool = False
    HTTPS: bool | None = None

    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    CSRF_TRUSTED_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=list)

    PUBLIC_URL: str = "http://localhost:8000"
    INGEST_REDIS_URL: str = ""
    INGEST_REQUESTS_PER_MINUTE: int = Field(default=120, gt=0)

    DEFAULT_PLAN: str = Field(
        default="self_hosted", min_length=1, max_length=64, pattern=r"^[-a-zA-Z0-9_]+$"
    )
    SIGNUP_MODE: Literal["open", "invite_only", "closed"] = "open"

    OPS_EMAIL: str = ""

    SENTRY_DSN: str = ""
    FRONTEND_SENTRY_DSN: HttpUrl | Literal[""] = ""
    MARKETING_ENABLED: bool = False
    UMAMI_SITE_ID: str = ""

    # Audit entries (org activity + user security logs) older than this are
    # pruned daily by the worker.
    AUDIT_RETENTION_DAYS: int = 60

    ADVISOR_RETENTION_DAYS: int = 90

    SECRETS_KEY: str = ""

    # Grace before a failing domain re-check pauses SSO sign-ins (the claim is
    # held throughout); keeps a transient DNS problem from locking members out.
    SSO_PAUSE_GRACE_HOURS: int = 24

    STRIPE_SECRET_KEY: str = Field(default="", validation_alias="STRIPE_SECRET_KEY")
    STRIPE_WEBHOOK_SECRET: str = Field(default="", validation_alias="STRIPE_WEBHOOK_SECRET")
    STRIPE_PRICE_TEAM_MONTHLY: str = Field(default="", validation_alias="STRIPE_PRICE_TEAM_MONTHLY")
    STRIPE_AUTOMATIC_TAX: bool = Field(default=False, validation_alias="STRIPE_AUTOMATIC_TAX")

    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    MICROSOFT_CLIENT_ID: str = ""
    MICROSOFT_CLIENT_SECRET: str = ""

    DATABASE_URL: str = Field(
        default="postgres://pgeye:pgeye@localhost:5433/pgeye",
        validation_alias="DATABASE_URL",
    )

    EMAIL_BACKEND: str = Field(
        default="django.core.mail.backends.console.EmailBackend",
        validation_alias="EMAIL_BACKEND",
    )
    DEFAULT_FROM_EMAIL: str = Field(
        default="pgeye <support@pgeye.local>", validation_alias="DEFAULT_FROM_EMAIL"
    )
    EMAIL_HOST: str = Field(default="", validation_alias="EMAIL_HOST")
    EMAIL_PORT: int = Field(default=587, validation_alias="EMAIL_PORT")
    EMAIL_HOST_USER: str = Field(default="", validation_alias="EMAIL_HOST_USER")
    EMAIL_HOST_PASSWORD: str = Field(default="", validation_alias="EMAIL_HOST_PASSWORD")
    EMAIL_TIMEOUT: int = Field(default=10, gt=0, validation_alias="EMAIL_TIMEOUT")
    EMAIL_USE_TLS: bool = Field(default=True, validation_alias="EMAIL_USE_TLS")

    @field_validator("FRONTEND_SENTRY_DSN")
    @classmethod
    def _public_sentry_dsn(cls, value: HttpUrl | Literal[""]) -> HttpUrl | Literal[""]:
        """Only expose a browser DSN with a public key and a numeric project ID."""
        if value and (
            not value.username
            or value.password
            or not (value.path or "").rstrip("/").rsplit("/", 1)[-1].isdecimal()
        ):
            raise ValueError("Use a public Sentry DSN for the browser")
        return value

    @field_validator("ALLOWED_HOSTS", "CSRF_TRUSTED_ORIGINS", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        # Accept comma-separated strings (our .env convention) as well as the
        # JSON lists Pydantic would otherwise expect for a list field.
        """Accept either a list or comma-separated settings values."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value


CONFIG = Settings()

_SECRET_KEY_IS_EPHEMERAL = not CONFIG.SECRET_KEY
SECRET_KEY = CONFIG.SECRET_KEY or secrets.token_urlsafe(64)
DEBUG = CONFIG.DEBUG
PGEYE_HTTPS = CONFIG.HTTPS if CONFIG.HTTPS is not None else not DEBUG

if CONFIG.SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=CONFIG.SENTRY_DSN,
        environment="development" if DEBUG else "production",
        traces_sample_rate=0.0,
        send_default_pii=False,
        include_local_variables=False,
    )

PGEYE_PUBLIC_URL = CONFIG.PUBLIC_URL
PGEYE_DEFAULT_PLAN = CONFIG.DEFAULT_PLAN
PGEYE_SIGNUP_MODE = CONFIG.SIGNUP_MODE
PGEYE_FRONTEND_SENTRY_DSN = str(CONFIG.FRONTEND_SENTRY_DSN)
PGEYE_MARKETING_ENABLED = CONFIG.MARKETING_ENABLED
PGEYE_UMAMI_SITE_ID = CONFIG.UMAMI_SITE_ID.strip()
PGEYE_OPS_EMAIL = CONFIG.OPS_EMAIL
PGEYE_AUDIT_RETENTION_DAYS = CONFIG.AUDIT_RETENTION_DAYS
PGEYE_ADVISOR_RETENTION_DAYS = CONFIG.ADVISOR_RETENTION_DAYS
PGEYE_SECRETS_KEY = CONFIG.SECRETS_KEY
# How long a verified domain may fail re-verification before SSO sign-ins are
# paused. The verified claim is held throughout (a squatter can't re-verify);
# this grace only delays the login block so a DNS blip is not an outage.
PGEYE_SSO_PAUSE_GRACE_HOURS = CONFIG.SSO_PAUSE_GRACE_HOURS

STRIPE_SECRET_KEY = CONFIG.STRIPE_SECRET_KEY
STRIPE_WEBHOOK_SECRET = CONFIG.STRIPE_WEBHOOK_SECRET
STRIPE_PRICE_TEAM_MONTHLY = CONFIG.STRIPE_PRICE_TEAM_MONTHLY
STRIPE_AUTOMATIC_TAX = CONFIG.STRIPE_AUTOMATIC_TAX
_public_host = urlparse(PGEYE_PUBLIC_URL).hostname

ALLOWED_HOSTS = list(CONFIG.ALLOWED_HOSTS)
if DEBUG and not ALLOWED_HOSTS:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]
if _public_host and _public_host not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(_public_host)
if not DEBUG and not ALLOWED_HOSTS:
    raise RuntimeError("No allowed hosts configured. Set PGEYE_ALLOWED_HOSTS or PGEYE_PUBLIC_URL.")

INSTALLED_APPS = [
    "config.admin_apps.PgeyeAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "chancy.contrib.django",
    "chancy.plugins.cron.django",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.mfa",
    "allauth.headless",
    "allauth.usersessions",
    "allauth.socialaccount.providers.saml",
    "apps.accounts",
    "apps.targets",
    "apps.ingest",
    "apps.collection",
    "apps.audit",
    "apps.billing",
    "apps.advisors",
    "apps.notifications",
    "apps.marketing",
]

SOCIALACCOUNT_PROVIDERS: dict[str, dict[str, list[dict[str, str]]]] = {}
_oauth_providers = {
    "google": (CONFIG.GOOGLE_CLIENT_ID, CONFIG.GOOGLE_CLIENT_SECRET),
    "github": (CONFIG.GITHUB_CLIENT_ID, CONFIG.GITHUB_CLIENT_SECRET),
    "microsoft": (CONFIG.MICROSOFT_CLIENT_ID, CONFIG.MICROSOFT_CLIENT_SECRET),
}
for _name, (_client_id, _secret) in _oauth_providers.items():
    if _client_id and _secret:
        INSTALLED_APPS.append(f"allauth.socialaccount.providers.{_name}")
        SOCIALACCOUNT_PROVIDERS[_name] = {
            "APPS": [{"client_id": _client_id, "secret": _secret}],
        }

MIDDLEWARE = [
    "config.middleware.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "apps.accounts.middleware.SecurityHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.accounts.middleware.OrganizationMiddleware",
]

ROOT_URLCONF = "config.urls"
ASGI_APPLICATION = "config.asgi.application"
WSGI_APPLICATION = None

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "config" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "config.context_processors.analytics",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

_parsed = urlparse(CONFIG.DATABASE_URL)


class DatabaseConfig(TypedDict):
    ENGINE: str
    NAME: str
    USER: str
    PASSWORD: str
    HOST: str
    PORT: str
    CONN_MAX_AGE: int
    OPTIONS: dict[str, object]


DATABASES: dict[str, DatabaseConfig] = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": (_parsed.path or "/pgeye").lstrip("/"),
        "USER": _parsed.username or "pgeye",
        "PASSWORD": _parsed.password or "",
        "HOST": _parsed.hostname or "localhost",
        "PORT": str(_parsed.port or 5432),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {
            "application_name": "pgeye-web",
            "pool": {"min_size": 1, "max_size": 10, "timeout": 10},
        },
    },
}

AUTH_USER_MODEL = "accounts.User"

PGEYE_INGEST_RATELIMIT_ENABLED = bool(CONFIG.INGEST_REDIS_URL)
RATELIMIT_USE_CACHE = "ingest_limits" if PGEYE_INGEST_RATELIMIT_ENABLED else "throttles"
RATELIMIT_ENABLE = True
RATELIMIT_FAIL_OPEN = True
PGEYE_INGEST_REQUESTS_PER_MINUTE = CONFIG.INGEST_REQUESTS_PER_MINUTE

CACHES: dict[str, dict[str, str | dict[str, float]]] = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "pgeye_cache",
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
    "throttles": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "throttles",
    },
}

if PGEYE_INGEST_RATELIMIT_ENABLED:
    CACHES[RATELIMIT_USE_CACHE] = {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": CONFIG.INGEST_REDIS_URL,
        "OPTIONS": {"socket_connect_timeout": 0.25, "socket_timeout": 0.25},
    }

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

ACCOUNT_ADAPTER = "apps.accounts.allauth.AccountAdapter"
SOCIALACCOUNT_ADAPTER = "apps.accounts.allauth.SocialAdapter"
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*"]
ACCOUNT_SIGNUP_FORM_CLASS = "apps.accounts.allauth.SignupExtraForm"
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_CHANGE_EMAIL = True
ACCOUNT_DEFAULT_HTTP_PROTOCOL = "https" if PGEYE_HTTPS else "http"
ACCOUNT_EMAIL_SUBJECT_PREFIX = "[pgeye] "
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True

MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "pgeye"

ACCOUNT_REAUTHENTICATION_REQUIRED = True
ACCOUNT_REAUTHENTICATION_TIMEOUT = 300
ACCOUNT_EMAIL_NOTIFICATIONS = True

HEADLESS_ONLY = True
HEADLESS_CLIENTS = ("browser",)
HEADLESS_FRONTEND_URLS = {
    "account_confirm_email": PGEYE_PUBLIC_URL + "/verify-email?key={key}",
    "account_reset_password": PGEYE_PUBLIC_URL + "/forgot",
    "account_reset_password_from_key": PGEYE_PUBLIC_URL + "/reset?key={key}",
    "account_signup": PGEYE_PUBLIC_URL + "/signup",
    "socialaccount_login_error": PGEYE_PUBLIC_URL + "/login?error=social",
}

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "config" / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}


def spa_asset_headers(headers: Headers, path: str, url: str) -> None:
    """Apply the cache policy for compiled SPA assets."""
    if url.endswith(("/spa/assets/index.js", "/spa/assets/index.css")):
        headers["Cache-Control"] = "no-cache"


WHITENOISE_ADD_HEADERS_FUNCTION = spa_asset_headers
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG
WHITENOISE_ROOT = BASE_DIR / "config" / "root"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Sessions / CSRF / transport security -----------------------------------
# Session-based auth for the SPA (same-origin in production; CORS-safe).
SESSION_COOKIE_NAME = "pgeye_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = PGEYE_HTTPS
CSRF_COOKIE_NAME = "pgeye_csrf"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = PGEYE_HTTPS
CSRF_TRUSTED_ORIGINS = list(CONFIG.CSRF_TRUSTED_ORIGINS)
if DEBUG:
    CSRF_TRUSTED_ORIGINS = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        *CSRF_TRUSTED_ORIGINS,
    ]
if PGEYE_HTTPS and _public_host:
    _public_origin = f"{urlparse(PGEYE_PUBLIC_URL).scheme or 'https'}://{_public_host}"
    if _public_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_public_origin)

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https") if PGEYE_HTTPS else None
_TRUSTED_PROXIES = 1 if PGEYE_HTTPS else 0
ALLAUTH_TRUSTED_PROXY_COUNT = _TRUSTED_PROXIES
NINJA_NUM_PROXIES = _TRUSTED_PROXIES

# Always-on response headers (safe over plain HTTP too). CSP + Permissions-Policy
# are emitted by apps.accounts.middleware.SecurityHeadersMiddleware.
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

CHANCY_PREFIX = "pgeye_chancy_"

DATA_UPLOAD_MAX_MEMORY_SIZE = 8 * 1024 * 1024

EMAIL_BACKEND = CONFIG.EMAIL_BACKEND
DEFAULT_FROM_EMAIL = CONFIG.DEFAULT_FROM_EMAIL
EMAIL_HOST = CONFIG.EMAIL_HOST
EMAIL_PORT = CONFIG.EMAIL_PORT
EMAIL_HOST_USER = CONFIG.EMAIL_HOST_USER
EMAIL_HOST_PASSWORD = CONFIG.EMAIL_HOST_PASSWORD
EMAIL_TIMEOUT = CONFIG.EMAIL_TIMEOUT
EMAIL_USE_TLS = CONFIG.EMAIL_USE_TLS

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "concise": {"format": "%(asctime)s %(levelname)-7s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "concise",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django.db.backends": {"level": "WARNING"},
        "chancy": {"level": "INFO"},
    },
}
