"""Shared test helpers, and a real Postgres for the store and API tests (Testcontainers).

testcontainers-python cannot reuse containers between runs, so each run that needs the
database starts one and removes it at the end. Database tests empty the tables first:
grouping looks at every open incident, so one test's incidents would join another's.
"""

import time
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from incident_agent.alerts import Alert
from incident_agent.app import Investigators, create_app
from incident_agent.config import Settings
from incident_agent.llm.base import ToolSpec
from incident_agent.llm.fake import FakeProvider
from incident_agent.loop import Investigator
from incident_agent.smoke import smoke_script
from incident_agent.store import Store, create_pool
from incident_agent.tools import ToolOutcome
from incident_agent.topology import Topology, load_topology

REPO_ROOT = Path(__file__).resolve().parents[2]
TOPOLOGY_FILE = REPO_ROOT / "topology.yaml"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=15)
TOPOLOGY_RESULT = '{"nodes":{"payment-service":{},"redis":{}}}'


class FakeTools:
    """Every call gets the next id; outputs are fixed per tool name."""

    def __init__(self, outputs: Mapping[str, str | ToolOutcome] | None = None) -> None:
        self.outputs = dict(outputs or {"get_service_topology": '{"nodes":["redis"]}'})
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[ToolSpec]:
        return [ToolSpec(name, f"{name} tool", {"type": "object"}) for name in self.outputs]

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        self.calls.append((name, dict(arguments)))
        output = self.outputs[name]
        if isinstance(output, ToolOutcome):
            return output
        return ToolOutcome(f"tc_{len(self.calls):016x}", output)


def alert(fingerprint: str, service: str, status: str = "firing", **changes: Any) -> Alert:
    body: dict[str, Any] = {
        "status": status,
        "labels": {"alertname": "HighErrorRate", "job": service, "severity": "critical"},
        "annotations": {"summary": f"{service} fails"},
        "startsAt": "2026-12-15T11:58:00Z",
        "endsAt": "2026-12-15T12:10:00Z" if status == "resolved" else "0001-01-01T00:00:00Z",
        "fingerprint": fingerprint,
    }
    body.update(changes)
    return Alert.model_validate(body)


def smoke_investigator(topology: Topology) -> Investigator:
    """Diagnoses payment-service, category dependency_down, after one tool call."""
    return Investigator(
        FakeProvider(smoke_script()),
        FakeTools({"get_service_topology": TOPOLOGY_RESULT}),
        topology.nodes,
    )


@pytest.fixture(scope="session")
def topology() -> Topology:
    return load_topology(TOPOLOGY_FILE)


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    # Same image as docker-compose.yml.
    container = PostgresContainer(
        "pgvector/pgvector:0.8.7-pg17",
        username="agent_svc",
        password="test-only",
        dbname="agent",
        driver=None,
    )
    container.start()
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def settings(postgres: PostgresContainer) -> Settings:
    return Settings(
        db_host=postgres.get_container_host_ip(),
        db_port=int(postgres.get_exposed_port(5432)),
        db_password="test-only",
        topology_file=str(TOPOLOGY_FILE),
        llm_provider="fake",
        settle_s=0,
        # TestClient sends Host: testserver.
        allowed_hosts="testserver",
    )


@pytest.fixture
async def store(settings: Settings) -> AsyncIterator[Store]:
    pool = create_pool(settings)
    await pool.open(wait=True)
    store = Store(pool)
    await store.apply_schema()
    async with pool.connection() as conn:
        await conn.execute("TRUNCATE incidents CASCADE")
    try:
        yield store
    finally:
        await pool.close()


# --- HTTP API ---------------------------------------------------------------


@pytest.fixture
def flags_dir(tmp_path: Path) -> Path:
    """The agent's read-only view of the services' flag files."""
    directory = tmp_path / "flags"
    directory.mkdir()
    return directory


@pytest.fixture
def client(settings: Settings, topology: Topology, flags_dir: Path) -> Iterator[TestClient]:
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
    ) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS incidents (id uuid)")
        conn.execute("TRUNCATE incidents CASCADE")
    chosen = Investigators("fake", "smoke-script", lambda: smoke_investigator(topology))
    app_settings = settings.model_copy(update={"flags_dir": str(flags_dir)})
    with TestClient(create_app(app_settings, investigators_override=chosen)) as test_client:
        yield test_client


def payload(*alerts: dict[str, Any]) -> dict[str, Any]:
    return {"version": "4", "status": "firing", "receiver": "agent", "alerts": list(alerts)}


def webhook_alert(fingerprint: str, service: str) -> dict[str, Any]:
    return {
        "status": "firing",
        "labels": {"alertname": "ServiceDown", "job": service},
        "annotations": {"summary": f"{service} is down"},
        "startsAt": "2026-12-15T11:58:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "fingerprint": fingerprint,
    }


def wait_for_status(client: TestClient, incident_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        incident: dict[str, Any] = client.get(f"/incidents/{incident_id}").json()
        if incident["status"] not in ("pending", "investigating"):
            return incident
        time.sleep(0.05)
    raise AssertionError(f"incident {incident_id} still {incident['status']}")
