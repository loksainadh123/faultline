"""Connection pool and schema setup (plain SQL with psycopg 3, no ORM)."""

from collections.abc import Awaitable, Callable
from importlib.resources import files
from typing import Any

from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from notification_service.config import Settings

# Any constant works; it only has to be the same for every instance of this service.
_SCHEMA_LOCK_ID = 4_201_002


def conninfo(settings: Settings) -> str:
    return make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        connect_timeout=5,
        application_name="notification-service",
    )


def create_pool(
    settings: Settings,
    configure: Callable[[AsyncConnection[Any]], Awaitable[None]] | None = None,
) -> AsyncConnectionPool:
    """`configure` runs on every new connection (used to add query tracing)."""
    # open=False: the pool is opened in the app's lifespan, inside the running event loop.
    return AsyncConnectionPool(
        conninfo(settings),
        min_size=1,
        max_size=settings.db_pool_max,
        open=False,
        timeout=5,
        configure=configure,
    )


async def apply_schema(pool: AsyncConnectionPool) -> None:
    """Creates the tables if needed. Safe with several instances starting at once."""
    schema = files("notification_service").joinpath("schema.sql").read_text()
    async with pool.connection() as conn, conn.transaction():
        # CREATE TABLE IF NOT EXISTS is not safe against a concurrent CREATE: two instances
        # could both see "not exists". The advisory lock makes them take turns.
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK_ID,))
        await conn.execute(schema)  # a file shipped with the service, never user input
