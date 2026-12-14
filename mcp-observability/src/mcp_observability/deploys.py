"""`get_recent_deploys`: what changed recently, from the deploy log (faultline.deploys).

Read as mcp_reader, a role that can only SELECT this table and whose sessions are
read-only (infra/postgres/mcp-reader.sql). Each call opens and closes its own
connection: Postgres allows 60 connections, a ceiling the pool-exhaustion scenario
relies on, and an investigation shouldn't hold any while idle.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import psycopg
from pydantic import BaseModel, Field

from mcp_observability.errors import ToolCallError
from mcp_observability.metrics import iso
from mcp_observability.toolkit import ToolFn, ToolOutput
from mcp_observability.topology import Service

MAX_DEPLOYS = 50

Hours = Annotated[int, Field(ge=1, le=168, description="How far back to look, in hours.")]

QUERY = """
SELECT service, version, git_sha, deployed_at, changed_flags
FROM deploys
WHERE deployed_at >= %(since)s
  AND (%(service)s::text IS NULL OR service = %(service)s)
ORDER BY deployed_at DESC
LIMIT %(limit)s
"""


@dataclass(frozen=True)
class Database:
    host: str
    port: int
    name: str
    user: str
    password: str = ""

    def __repr__(self) -> str:
        return f"Database({self.user}@{self.host}:{self.port}/{self.name})"


class Deploy(BaseModel):
    service: str
    version: str
    git_sha: str
    deployed_at: str
    minutes_ago: int
    # Feature flags the deploy changed: {"flag": value}, null for a flag it removed.
    changed_flags: dict[str, Any]


class DeploysResult(ToolOutput):
    items_field = "deploys"

    service: Service | None
    since: str
    # Newest first.
    deploys: list[Deploy]


async def fetch(database: Database, since: datetime, service: Service | None) -> list[Any]:
    if not database.password:
        raise ToolCallError("the deploy log is not configured (no database password)")
    try:
        async with await psycopg.AsyncConnection.connect(
            host=database.host,
            port=database.port,
            dbname=database.name,
            user=database.user,
            password=database.password,
            connect_timeout=3,
            application_name="mcp-observability",
            # The role already has these defaults; set them here too, so the guarantee
            # doesn't depend on the database having been set up right.
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
        ) as conn:
            cursor = await conn.execute(
                QUERY,
                {
                    "since": since,
                    "service": service.value if service else None,
                    "limit": MAX_DEPLOYS,
                },
            )
            return await cursor.fetchall()
    except psycopg.OperationalError as exc:
        raise ToolCallError(
            f"the deploy log database is unreachable ({type(exc).__name__})"
        ) from None
    except psycopg.Error as exc:
        raise ToolCallError(f"reading the deploy log failed ({type(exc).__name__})") from None


def make_get_recent_deploys(
    database: Database, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ToolFn:
    async def get_recent_deploys(
        service: Service | None = None, hours: Hours = 24
    ) -> DeploysResult:
        """Deploys in the last `hours` (all services, or one), newest first: version, git
        commit, when it began serving, and the feature flags it changed. A deploy shortly
        before symptoms started is a suspect, not proof."""
        current = now()
        since = current - timedelta(hours=hours)
        rows = await fetch(database, since, service)
        return DeploysResult(
            service=service,
            since=iso(since.timestamp()),
            deploys=[
                Deploy(
                    service=row[0],
                    version=row[1],
                    git_sha=row[2],
                    deployed_at=iso(row[3].timestamp()),
                    minutes_ago=int((current - row[3]).total_seconds() // 60),
                    changed_flags=row[4],
                )
                for row in rows
            ],
        )

    return get_recent_deploys
