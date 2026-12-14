from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from testcontainers.community.postgres import PostgresContainer

from mcp_observability.config import Settings
from mcp_observability.db import Database

REPO_ROOT = Path(__file__).resolve().parents[2]
TOPOLOGY_FILE = REPO_ROOT / "topology.yaml"
NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)


def matrix(
    *series: tuple[dict[str, str], Sequence[float | str]], step_s: int = 30
) -> dict[str, Any]:
    """A query_range success body; each series' values start 15 minutes before NOW."""
    start = NOW.timestamp() - 15 * 60
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": labels,
                    "values": [[start + i * step_s, str(v)] for i, v in enumerate(values)],
                }
                for labels, values in series
            ],
        },
    }


class FakePrometheus:
    """Answers /api/v1/query_range from `respond(promql)` and records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Callable[[str], httpx.Response] = lambda _: httpx.Response(
            200, json=matrix(({"job": "x"}, [1, 2, 3]))
        )

    @property
    def queries(self) -> list[str]:
        return [r.url.params["query"] for r in self.requests]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            assert request.url.path == "/api/v1/query_range"
            return self.respond(request.url.params["query"])

        return httpx.MockTransport(handle)


class FakeHttp:
    """Answers each request from the handler registered for its path; records them all."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def params(self, path: str) -> list[dict[str, str]]:
        return [dict(r.url.params) for r in self.requests if r.url.path == path]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            for prefix, respond in self.routes.items():
                if request.url.path.startswith(prefix):
                    return respond(request)
            return httpx.Response(404, text="no route")

        return httpx.MockTransport(handle)


@pytest.fixture
def http() -> FakeHttp:
    return FakeHttp()


@pytest.fixture
def prometheus() -> FakePrometheus:
    return FakePrometheus()


@pytest.fixture
def settings() -> Settings:
    return Settings(prometheus_url="http://prometheus:9090", topology_file=str(TOPOLOGY_FILE))


# --- Postgres (Testcontainers) ---------------------------------------------------------

SUPERUSER_PASSWORD = "superuser-test-only"
SVC_PASSWORD = "svc-test-only"
READER_PASSWORD = "reader-test-only"
INDEXER_PASSWORD = "indexer-test-only"


def run_sql_file(
    container: PostgresContainer, name: str, environment: dict[str, str]
) -> tuple[int, str]:
    """Runs infra/postgres/<name> the way scripts/setup-agent-db.sh does."""
    code, output = container.get_wrapped_container().exec_run(
        ["psql", "-U", "postgres", "-d", "faultline", "-q", "-f", name],
        workdir="/etc/faultline/postgres",
        environment=environment,
    )
    return code, output.decode()


def superuser(container: PostgresContainer, sql: str) -> None:
    code, output = container.get_wrapped_container().exec_run(
        ["psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql]
    )
    assert code == 0, output.decode()


def database(
    container: PostgresContainer,
    user: str = "mcp_reader",
    password: str = READER_PASSWORD,
    name: str = "faultline",
) -> Database:
    return Database(
        host=container.get_container_host_ip(),
        port=int(container.get_exposed_port(5432)),
        name=name,
        user=user,
        password=password,
    )


def connect(
    container: PostgresContainer, user: str, password: str, dbname: str = "faultline"
) -> psycopg.Connection:
    db = database(container, user, password)
    return psycopg.connect(
        host=db.host, port=db.port, dbname=dbname, user=user, password=password, autocommit=True
    )


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    """One container for every database test: the image docker-compose.yml runs, with
    infra/postgres mounted where Compose mounts it and the agent's roles set up by the
    same SQL files `make up-agent` applies."""
    container = PostgresContainer(
        "pgvector/pgvector:0.8.7-pg17",
        username="postgres",
        password=SUPERUSER_PASSWORD,
        dbname="faultline",
        driver=None,
    ).with_volume_mapping(str(REPO_ROOT / "infra" / "postgres"), "/etc/faultline/postgres", "ro")
    container.start()
    try:
        # What infra/postgres/init does for the faultline and orders databases.
        superuser(container, f"CREATE ROLE faultline_svc LOGIN PASSWORD '{SVC_PASSWORD}'")
        superuser(container, "ALTER DATABASE faultline OWNER TO faultline_svc")
        superuser(container, "REVOKE ALL ON DATABASE faultline FROM PUBLIC")
        superuser(container, "CREATE DATABASE orders")
        superuser(container, "REVOKE ALL ON DATABASE orders FROM PUBLIC")
        for name, environment in [
            ("mcp-reader.sql", {"MCP_DB_PASSWORD": READER_PASSWORD}),
            ("runbook-index.sql", {"RUNBOOK_DB_PASSWORD": INDEXER_PASSWORD}),
        ]:
            code, output = run_sql_file(container, name, environment)
            assert code == 0, output
        yield container
    finally:
        container.stop()
