"""get_recent_deploys and the mcp_reader role, against a real Postgres (Testcontainers).

The role is created by the same infra/postgres/mcp-reader.sql that `make up-agent`
applies (see the postgres fixture in conftest.py), so these tests also prove what the
role can't do.
"""

from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer

from mcp_observability.db import Database
from mcp_observability.deploys import DeploysResult, make_get_recent_deploys
from mcp_observability.errors import ToolCallError
from mcp_observability.topology import Service

from conftest import (
    NOW,
    READER_PASSWORD,
    SUPERUSER_PASSWORD,
    SVC_PASSWORD,
    connect,
    database,
    run_sql_file,
)


@pytest.fixture(scope="module")
def deploys(postgres: PostgresContainer) -> None:
    # Written as deploy.sh writes them: as the table's owner.
    with connect(postgres, "faultline_svc", SVC_PASSWORD) as conn:
        for service, version, hours_ago, flags in [
            ("payment-service", "v1", 30, "{}"),
            ("payment-service", "v2", 2, '{"npe_on_refund": true}'),
            ("inventory-service", "v7", 1, "{}"),
        ]:
            conn.execute(
                "INSERT INTO deploys (service, version, git_sha, deployed_at, changed_flags)"
                " VALUES (%s, %s, %s, %s, %s)",
                (service, version, "a" * 40, NOW - timedelta(hours=hours_ago), flags),
            )


async def test_lists_recent_deploys_newest_first(
    postgres: PostgresContainer, deploys: None
) -> None:
    tool = make_get_recent_deploys(database(postgres), lambda: NOW)
    result = await tool(service=None, hours=24)
    assert isinstance(result, DeploysResult)
    assert [(d.service, d.version) for d in result.deploys] == [
        ("inventory-service", "v7"),
        ("payment-service", "v2"),
    ]
    payment = result.deploys[1]
    assert payment.changed_flags == {"npe_on_refund": True}
    assert payment.minutes_ago == 120
    assert payment.deployed_at == "2026-12-14T10:00:00Z"
    assert result.since == "2026-12-13T12:00:00Z"


async def test_filters_by_service_and_range(postgres: PostgresContainer, deploys: None) -> None:
    tool = make_get_recent_deploys(database(postgres), lambda: NOW)
    result = await tool(service=Service.PAYMENT, hours=48)
    assert isinstance(result, DeploysResult)
    assert [d.version for d in result.deploys] == ["v2", "v1"]


def test_the_role_cannot_write_even_with_read_only_switched_off(
    postgres: PostgresContainer, deploys: None
) -> None:
    with connect(postgres, "mcp_reader", READER_PASSWORD) as conn:
        assert conn.execute("SELECT count(*) FROM deploys").fetchone() == (3,)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("DELETE FROM deploys")
        # The session default is only the first layer: the role has no write privilege.
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM deploys")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE TABLE notes (x int)")


def test_the_role_cannot_reach_other_databases(postgres: PostgresContainer) -> None:
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        connect(postgres, "mcp_reader", READER_PASSWORD, dbname="orders")


def test_the_role_cannot_run_long_queries(postgres: PostgresContainer) -> None:
    with (
        connect(postgres, "mcp_reader", READER_PASSWORD) as conn,
        pytest.raises(psycopg.errors.QueryCanceled),
    ):
        conn.execute("SELECT pg_sleep(6)")


def test_the_setup_is_idempotent_and_updates_the_password(postgres: PostgresContainer) -> None:
    code, output = run_sql_file(
        postgres, "mcp-reader.sql", {"MCP_DB_PASSWORD": "rotated-test-only"}
    )
    assert code == 0, output
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        connect(postgres, "mcp_reader", READER_PASSWORD)
    code, output = run_sql_file(postgres, "mcp-reader.sql", {"MCP_DB_PASSWORD": READER_PASSWORD})
    assert code == 0, output
    connect(postgres, "mcp_reader", READER_PASSWORD).close()


def test_the_setup_refuses_to_run_without_a_password(postgres: PostgresContainer) -> None:
    code, output = run_sql_file(postgres, "mcp-reader.sql", {})
    assert code != 0
    assert "MCP_DB_PASSWORD is not set" in output


async def test_a_missing_password_is_a_tool_error() -> None:
    tool = make_get_recent_deploys(Database("localhost", 1, "faultline", "mcp_reader"))
    with pytest.raises(ToolCallError, match="not configured"):
        await tool()


async def test_an_unreachable_database_is_a_tool_error() -> None:
    # Port 1 on localhost: nothing listens there.
    tool = make_get_recent_deploys(Database("127.0.0.1", 1, "faultline", "mcp_reader", "x"))
    with pytest.raises(ToolCallError, match="unreachable \\(OperationalError\\)"):
        await tool()


async def test_a_failing_query_is_a_tool_error(postgres: PostgresContainer) -> None:
    # faultline_svc can connect but, as owner, that isn't the point: point the tool at a
    # database where the table doesn't exist.
    db = database(postgres, "postgres", SUPERUSER_PASSWORD)
    tool = make_get_recent_deploys(
        Database(db.host, db.port, "postgres", db.user, db.password), lambda: datetime.now(UTC)
    )
    with pytest.raises(ToolCallError, match="reading the deploy log failed \\(UndefinedTable\\)"):
        await tool()


def test_database_repr_hides_the_password() -> None:
    assert "secret" not in repr(Database("h", 1, "d", "u", "secret"))
