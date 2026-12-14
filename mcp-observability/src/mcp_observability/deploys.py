"""`get_recent_deploys`: what changed recently, from the deploy log (faultline.deploys),
read as mcp_reader (see db.py)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from pydantic import BaseModel, Field

from mcp_observability.db import Database, read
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
        rows = await read(
            database,
            QUERY,
            {"since": since, "service": service.value if service else None, "limit": MAX_DEPLOYS},
            what="the deploy log",
        )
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
