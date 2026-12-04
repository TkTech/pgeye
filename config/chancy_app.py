from __future__ import annotations

import logging
from functools import cache

from chancy import Chancy, Queue
from chancy.plugins.cron import Cron
from django.conf import settings

log = logging.getLogger("pgeye.chancy")

QUEUES = [
    Queue(
        "ingest",
        concurrency=4,
        executor=Chancy.Executor.Process,
        polling_interval=1,
        eager_polling=True,
    ),
    Queue(
        "priority",
        concurrency=8,
        executor=Chancy.Executor.Threaded,
        polling_interval=1,
        eager_polling=True,
    ),
    Queue("notifications", concurrency=50, executor=Chancy.Executor.Async),
    Queue("default", concurrency=2, executor=Chancy.Executor.Process),
]


async def declare_queues(app: Chancy) -> None:
    """Upsert the queue topology. The worker calls this on boot (and the test
    fixture on session start) so tuning changes deploy without manual steps."""
    for queue in QUEUES:
        await app.declare(queue, upsert=True)


@cache
def get_chancy() -> Chancy:
    """Return the process-wide Chancy app, constructing it once.

    Reads the DSN from the live connection's settings_dict so pytest-django's
    test database (``test_pgeye``) is honored - settings.DATABASES still holds
    the production name during a test session.
    """
    from django.db import connection

    db = connection.settings_dict
    dsn = f"postgres://{db['USER']}:{db['PASSWORD']}@{db['HOST']}:{db['PORT']}/{db['NAME']}"
    return Chancy(
        dsn=dsn,
        prefix=settings.CHANCY_PREFIX,
        min_connection_pool_size=1,
        max_connection_pool_size=10,
        plugins=[Cron()],
    )
