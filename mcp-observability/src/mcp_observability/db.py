"""Read-only queries against the faultline database, as mcp_reader.

mcp_reader can only SELECT the tables the tools need, and its sessions are
read-only (infra/postgres/mcp-reader.sql). Each query opens and closes its own
connection: Postgres allows 60 connections, a ceiling the pool-exhaustion scenario
relies on, and an investigation shouldn't hold any while idle.
"""

from dataclasses import dataclass
from typing import Any

import psycopg

from mcp_observability.errors import ToolCallError


@dataclass(frozen=True)
class Database:
    host: str
    port: int
    name: str
    user: str
    password: str = ""

    def __repr__(self) -> str:
        return f"Database({self.user}@{self.host}:{self.port}/{self.name})"


async def read(
    database: Database, query: str, params: dict[str, Any], *, what: str
) -> list[tuple[Any, ...]]:
    """All rows of `query`. `what` names the data in error messages ("the deploy log")."""
    if not database.password:
        raise ToolCallError(f"{what} is not configured (no database password)")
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
            cursor = await conn.execute(query, params)
            return await cursor.fetchall()
    except psycopg.OperationalError as exc:
        raise ToolCallError(f"{what} database is unreachable ({type(exc).__name__})") from None
    except psycopg.Error as exc:
        raise ToolCallError(f"reading {what} failed ({type(exc).__name__})") from None


def vector_literal(vector: list[float]) -> str:
    """pgvector's text form, '[0.1,-0.2,...]': no Python adapter package needed."""
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"
