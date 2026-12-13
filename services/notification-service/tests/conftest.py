"""Real Postgres and Redpanda for the whole test session (Testcontainers).

Unlike the Java services, testcontainers-python can't reuse containers between runs, so
each run starts fresh ones and removes them at the end. Tests never assume empty tables
anyway: each works with its own new order and event IDs.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from psycopg_pool import AsyncConnectionPool
from testcontainers.community.kafka import RedpandaContainer
from testcontainers.community.postgres import PostgresContainer

from notification_service import db
from notification_service.config import Settings

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
EXAMPLE_ORDER_ID = "0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b"


class SmallRedpanda(RedpandaContainer):
    """The library's container asks Redpanda for 1 GB; use the docker-compose.yml settings."""

    def tc_start(self) -> None:
        host = self.get_container_host_ip()
        port = self.get_exposed_port(self.redpanda_port)
        script = (
            "rpk redpanda start --mode dev-container --smp 1 --memory 512M --reserve-memory 0M"
            " --overprovisioned"
            " --kafka-addr PLAINTEXT://0.0.0.0:29092,OUTSIDE://0.0.0.0:9092"
            f" --advertise-kafka-addr PLAINTEXT://127.0.0.1:29092,OUTSIDE://{host}:{port}"
        )
        self.create_file(script.encode(), self.TC_START_SCRIPT)


@pytest.fixture(scope="session")
def postgres() -> Iterator[PostgresContainer]:
    # Same image as docker-compose.yml.
    container = PostgresContainer(
        "pgvector/pgvector:0.8.7-pg17",
        username="notifications_svc",
        password="test-only",
        dbname="notifications",
        driver=None,
    )
    container.start()
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture(scope="session")
def redpanda() -> Iterator[SmallRedpanda]:
    container = SmallRedpanda("docker.redpanda.com/redpandadata/redpanda:v26.3.2")
    container.start(timeout=60)
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture(scope="session")
def settings(postgres: PostgresContainer) -> Settings:
    return Settings(
        db_host=postgres.get_container_host_ip(),
        db_port=int(postgres.get_exposed_port(5432)),
        db_password="test-only",
    )


@pytest.fixture(scope="session")
async def pool(settings: Settings) -> AsyncIterator[AsyncConnectionPool]:
    pool = db.create_pool(settings)
    await pool.open(wait=True)
    await db.apply_schema(pool)
    try:
        yield pool
    finally:
        await pool.close()


async def notifications_for(pool: AsyncConnectionPool, order_id: uuid.UUID) -> list[str]:
    """The messages recorded for an order, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT message FROM notifications WHERE order_id = %s ORDER BY created_at",
            (order_id,),
        )
        return [row[0] for row in await cur.fetchall()]


def payment_event(kind: str, order_id: uuid.UUID) -> bytes:
    """A contract example ("payment-succeeded" or "payment-failed") for another order."""
    text = (CONTRACTS / "examples" / f"{kind}.v1.json").read_text()
    event = json.loads(text.replace(EXAMPLE_ORDER_ID, str(order_id)))
    event["event_id"] = str(uuid.uuid4())
    return json.dumps(event).encode()


@pytest.fixture(scope="session")
async def kafka(redpanda: SmallRedpanda) -> AsyncIterator[str]:
    """Bootstrap address of the broker, with the payment topics created."""
    bootstrap = redpanda.get_bootstrap_server()
    admin = AIOKafkaAdminClient(bootstrap_servers=bootstrap)
    await admin.start()
    try:
        await admin.create_topics(
            [
                NewTopic(t, num_partitions=3, replication_factor=1)
                for t in ("payments.succeeded", "payments.failed")
            ]
        )
    finally:
        await admin.close()
    yield bootstrap


@pytest.fixture(scope="session")
async def producer(kafka: str) -> AsyncIterator[AIOKafkaProducer]:
    producer = AIOKafkaProducer(bootstrap_servers=kafka)
    await producer.start()
    try:
        yield producer
    finally:
        await producer.stop()


async def eventually(
    description: str, check: Callable[[], Awaitable[bool]], timeout: float = 15.0
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await check():
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"timed out after {timeout}s waiting for: {description}")
