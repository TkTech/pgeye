from __future__ import annotations

import os
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from psycopg import sql

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from chancy import Chancy, Worker
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.test import AsyncClient, Client, TransactionTestCase
    from pytest_django.plugin import DjangoDbBlocker

    from apps.accounts.models import Organization, User
    from apps.targets.models import Target


def pytest_configure(config: pytest.Config) -> None:
    """Prepare the static directory and install the transactional test cleanup hook."""
    from pathlib import Path

    from django.test import TransactionTestCase

    Path(__file__).resolve().parent.parent.joinpath("staticfiles").mkdir(exist_ok=True)
    TransactionTestCase._fixture_teardown = _flush_touched_tables


_STATIC_TABLES = {"django_content_type", "auth_permission"}
_flush_db: BaseDatabaseWrapper | None = None


@pytest.fixture(scope="session", autouse=True)
def _flush_connection(django_db_setup: None, django_db_blocker: DjangoDbBlocker) -> Iterator[None]:
    """Keep one database connection open for table cleanup across tests."""
    global _flush_db
    from django.db import DEFAULT_DB_ALIAS, connections

    _flush_db = connections.create_connection(DEFAULT_DB_ALIAS)
    with django_db_blocker.unblock(), _flush_db.cursor() as cur:
        cur.execute("CREATE TEMP TABLE seeded_plans AS TABLE billing_plan")
    yield
    _flush_db.close()


def _flush_touched_tables(self: TransactionTestCase) -> None:
    """Clear tables with test data. Truncate populated hypertables to release their chunks."""
    assert _flush_db is not None
    qn = _flush_db.ops.quote_name
    tables = _flush_db.introspection.django_table_names(only_existing=True, include_views=False)
    tables = set(tables) - _STATIC_TABLES
    _flush_db.ensure_connection()
    conn = _flush_db.connection
    with conn.transaction():
        hypertables = dict(
            conn.execute(
                "SELECT h.hypertable_name, EXISTS (SELECT FROM timescaledb_information.chunks c"
                " WHERE c.hypertable_schema = h.hypertable_schema"
                " AND c.hypertable_name = h.hypertable_name)"
                " FROM timescaledb_information.hypertables h"
            ).fetchall()
        )
        plain = sorted(tables - hypertables.keys())
        probe = " UNION ALL ".join(f"(SELECT %s FROM {qn(t)} LIMIT 1)" for t in plain)
        dirty = [row[0] for row in conn.execute(probe, plain).fetchall()]
        chunked = [qn(t) for t, has_chunks in hypertables.items() if has_chunks and t in tables]
        if chunked:
            conn.execute(f"TRUNCATE {', '.join(chunked)}")
        for t in dirty:
            conn.execute(f"DELETE FROM {qn(t)}")
        if "billing_plan" in dirty:
            conn.execute("INSERT INTO billing_plan SELECT * FROM seeded_plans")


@pytest_asyncio.fixture(scope="session")
async def chancy_app(
    django_db_setup: None, django_db_blocker: DjangoDbBlocker
) -> AsyncIterator[Chancy]:
    """Point spawned job executors at the test database and share the queue pool across tests."""
    from django.db import connection

    db = connection.settings_dict
    os.environ["DATABASE_URL"] = (
        f"postgres://{db['USER']}:{db['PASSWORD']}@{db['HOST']}:{db['PORT']}/{db['NAME']}"
    )

    from config.chancy_app import declare_queues, get_chancy

    app = get_chancy()
    stack = AsyncExitStack()
    with django_db_blocker.unblock():
        await stack.enter_async_context(app)  # opens the pool
        await app.migrate()
        await declare_queues(app)

    yield app

    with django_db_blocker.unblock():
        await stack.aclose()  # closes the pool


@pytest_asyncio.fixture
async def chancy_worker(chancy_app: Chancy, transactional_db: None) -> AsyncIterator[Worker]:
    """Drain in-flight jobs before transactional database cleanup takes its locks."""
    from chancy import Worker
    from django.conf import settings as dj_settings

    async with chancy_app.pool.connection() as conn:
        await conn.execute(
            sql.SQL("DELETE FROM {}").format(sql.Identifier(f"{dj_settings.CHANCY_PREFIX}jobs"))
        )

    worker = Worker(chancy_app, register_signal_handlers=False, shutdown_timeout=20)
    await worker.start()
    try:
        yield worker
    finally:
        if not await worker.stop():
            raise RuntimeError(
                "Chancy worker failed to drain in-flight jobs within its "
                "shutdown timeout; flushing now would deadlock."
            )


@pytest.fixture
def user(transactional_db: None) -> User:
    """Create a user whose login email already has a verification record."""
    from allauth.account.models import EmailAddress

    from apps.accounts.models import User

    u = User.objects.create_user(email="alice@example.com", password="testpass123")
    EmailAddress.objects.create(user=u, email=u.email, primary=True, verified=True)
    return u


@pytest.fixture
def organization(transactional_db: None, user: User) -> Organization:
    """Create a Team organization owned by the test user."""
    from apps.accounts.models import Membership, Organization

    org = Organization.objects.create(name="Acme", slug="acme", created_by=user, plan_id="team")
    Membership.objects.create(user=user, organization=org, role=Membership.Role.OWNER)
    return org


@pytest.fixture
def ingest_token() -> str:
    """Issue the credential shared by the target fixture and its agent requests."""
    from apps.targets.models import generate_ingest_token

    return generate_ingest_token()[0]


@pytest.fixture
def target(transactional_db: None, organization: Organization, ingest_token: str) -> Target:
    """Register a monitored server with the digest of the test agent's token."""
    from apps.targets.models import Target, hash_token

    return Target.objects.create(
        organization=organization, name="test-target", ingest_token_hash=hash_token(ingest_token)
    )


@pytest.fixture
def admin_client(admin_client: Client, admin_user: User) -> Client:
    """pytest-django's admin client, with the second factor the admin requires."""
    import time

    from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
    from allauth.mfa.models import Authenticator

    totp = Authenticator.objects.create(user=admin_user, type=Authenticator.Type.TOTP, data={})
    session = admin_client.session
    session[AUTHENTICATION_METHODS_SESSION_KEY] = [
        {"method": "mfa", "at": time.time(), "id": totp.pk, "type": "totp"}
    ]
    session.save()
    return admin_client


@pytest.fixture
def client() -> AsyncClient:
    """Django's AsyncClient - handles session cookies and CSRF natively."""
    from django.test import AsyncClient

    return AsyncClient()


@pytest_asyncio.fixture
async def authed_client(client: AsyncClient, user: User, organization: Organization) -> AsyncClient:
    """Async client logged in as ``user``, with ``organization`` as the active org."""
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = organization.slug
    await sync_to_async(session.save)()

    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    return client
