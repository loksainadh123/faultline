"""Shared test helpers, and a real Postgres for the store and API tests (Testcontainers).

testcontainers-python cannot reuse containers between runs, so each run that needs the
database starts one and removes it at the end. Database tests empty the tables first:
grouping looks at every open incident, so one test's incidents would join another's.
"""

from collections.abc import AsyncIterator, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from testcontainers.community.postgres import PostgresContainer

from incident_agent.config import Settings
from incident_agent.llm.base import ToolSpec
from incident_agent.store import Store, create_pool
from incident_agent.tools import ToolOutcome
from incident_agent.topology import Topology, load_topology

REPO_ROOT = Path(__file__).resolve().parents[2]
TOPOLOGY_FILE = REPO_ROOT / "topology.yaml"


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
