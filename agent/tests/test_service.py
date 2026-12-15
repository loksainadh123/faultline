"""The store, the worker and the HTTP API against a real Postgres (see conftest.py)."""

import asyncio
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient

from incident_agent.alerts import Alert
from incident_agent.app import Investigators, create_app, investigators
from incident_agent.config import Settings
from incident_agent.llm.base import LLMError
from incident_agent.llm.fake import FakeProvider
from incident_agent.loop import Investigation, Investigator, Outcome
from incident_agent.smoke import smoke_script
from incident_agent.store import Store
from incident_agent.topology import Topology
from incident_agent.worker import Worker

from conftest import FakeTools

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=15)
TOPOLOGY_RESULT = '{"nodes":{"payment-service":{},"redis":{}}}'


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
    return Investigator(
        FakeProvider(smoke_script()),
        FakeTools({"get_service_topology": TOPOLOGY_RESULT}),
        topology.nodes,
    )


# --- store ------------------------------------------------------------------


async def test_groups_alerts_into_incidents(store: Store, topology: Topology) -> None:
    def record(a: Alert, minutes: int = 0) -> Any:
        return store.record_alert(a, topology, now=NOW + timedelta(minutes=minutes), window=WINDOW)

    first, is_new = await record(alert("f1", "payment-service"))
    assert is_new
    assert await record(alert("f1", "payment-service"), 1) == (first, False)  # repeat
    assert await record(alert("f2", "redis"), 2) == (first, False)  # neighbor joins
    other, is_new = await record(alert("f3", "order-service-db"), 3)
    assert is_new and other != first

    incident = await store.get_incident(first)
    assert incident is not None
    assert [a["fingerprint"] for a in incident["alerts"]] == ["f1", "f2"]
    assert incident["last_alert_at"] == NOW + timedelta(minutes=2)
    assert incident["status"] == "pending" and incident["investigations"] == []


async def test_an_incident_resolves_with_its_last_alert(store: Store, topology: Topology) -> None:
    placed = await store.record_alert(
        alert("f1", "payment-service"), topology, now=NOW, window=WINDOW
    )
    await store.record_alert(alert("f2", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    incident_id = placed[0]

    resolved_f1 = alert("f1", "payment-service", "resolved")
    assert await store.record_alert(resolved_f1, topology, now=NOW, window=WINDOW) == (
        incident_id,
        False,
    )
    incident = await store.get_incident(incident_id)
    assert incident is not None and incident["resolved_at"] is None

    later = NOW + timedelta(minutes=5)
    await store.record_alert(alert("f2", "redis", "resolved"), topology, now=later, window=WINDOW)
    incident = await store.get_incident(incident_id)
    assert incident is not None and incident["resolved_at"] == later
    statuses = {a["fingerprint"]: (a["status"], a["ends_at"]) for a in incident["alerts"]}
    assert statuses["f1"] == ("resolved", datetime(2026, 12, 15, 12, 10, tzinfo=UTC))

    # Firing again after the incident closed: a new incident.
    again = await store.record_alert(
        alert("f1", "payment-service"), topology, now=later, window=WINDOW
    )
    assert again is not None and again[1] is True


async def test_an_unknown_resolved_alert_is_ignored(store: Store, topology: Topology) -> None:
    resolved = alert("nope", "redis", "resolved")
    assert await store.record_alert(resolved, topology, now=NOW, window=WINDOW) is None


async def test_saves_an_investigation_with_its_diagnosis(store: Store, topology: Topology) -> None:
    placed = await store.record_alert(
        alert("f1", "payment-service"), topology, now=NOW, window=WINDOW
    )
    assert placed is not None
    incident_id = placed[0]
    alerts = await store.claim(incident_id)
    assert alerts is not None and [a.fingerprint for a in alerts] == ["f1"]
    assert await store.claim(incident_id) is None  # already claimed

    result = await smoke_investigator(topology).investigate("alert")
    investigation_id = await store.save_investigation(
        incident_id, result, provider="fake", model="smoke-script", started_at=NOW
    )

    incident = await store.get_incident(incident_id)
    assert incident is not None
    assert incident["status"] == "needs_human"
    [investigation] = incident["investigations"]
    assert investigation["id"] == investigation_id
    assert investigation["outcome"] == "diagnosed"
    assert [s["tool_calls"] for s in investigation["steps"]] == [
        ["get_service_topology"],
        ["submit_diagnosis"],
    ]
    [call] = investigation["tool_calls"]
    assert call["tool_call_id"] == "tc_0000000000000001" and call["arguments"] == {}
    diagnosis = investigation["diagnosis"]
    assert diagnosis["root_cause_service"] == "payment-service"
    assert diagnosis["verified_fraction"] == 1.0
    assert diagnosis["evidence"][0]["verified"] is True

    [listed] = await store.list_incidents(10)
    assert listed["id"] == incident_id
    assert listed["services"] == ["payment-service"]
    assert listed["root_cause_service"] == "payment-service"


async def test_a_failed_investigation_marks_the_incident_failed(
    store: Store, topology: Topology
) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    failed = Investigation(Outcome.FAILED, error="boom")
    await store.save_investigation(placed[0], failed, provider="p", model="m", started_at=NOW)
    incident = await store.get_incident(placed[0])
    assert incident is not None and incident["status"] == "failed"
    assert incident["investigations"][0]["diagnosis"] is None


async def test_a_confident_diagnosis_marks_the_incident_diagnosed(
    store: Store, topology: Topology
) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    result = await smoke_investigator(topology).investigate("alert")
    assert result.diagnosis is not None
    result.diagnosis = result.diagnosis.model_copy(update={"needs_human": False})
    await store.save_investigation(placed[0], result, provider="p", model="m", started_at=NOW)
    incident = await store.get_incident(placed[0])
    assert incident is not None and incident["status"] == "diagnosed"


async def test_an_unknown_incident_is_none(store: Store) -> None:
    assert await store.get_incident(UUID(int=1)) is None


# --- worker -----------------------------------------------------------------


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


async def test_the_worker_waits_for_the_incident_to_settle(
    store: Store, topology: Topology
) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    sleeps = Sleeps()
    worker = Worker(
        store,
        lambda: smoke_investigator(topology),
        provider="fake",
        model="smoke-script",
        settle_s=30,
        now=lambda: NOW + timedelta(seconds=10),
        sleep=sleeps,
    )
    runner = asyncio.create_task(worker.run())
    worker.schedule(placed[0], NOW)
    await asyncio.sleep(0)
    await worker.drain()
    runner.cancel()
    assert sleeps.calls == [20.0]
    incident = await store.get_incident(placed[0])
    assert incident is not None and incident["status"] == "needs_human"


class Broken(Investigator):
    async def investigate(self, alerts: str) -> Investigation:
        raise LLMError("unexpected")


async def test_a_crashed_investigation_is_logged_and_the_worker_goes_on(
    store: Store, topology: Topology, caplog: pytest.LogCaptureFixture
) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    broken = Broken(FakeProvider([]), FakeTools(), topology.nodes)
    worker = Worker(store, lambda: broken, provider="p", model="m", settle_s=0, now=lambda: NOW)
    runner = asyncio.create_task(worker.run())
    worker.schedule(placed[0], NOW)
    await asyncio.sleep(0)
    await worker.drain()
    runner.cancel()
    assert "investigation crashed" in caplog.text
    # Left "investigating"; a restart marks it failed, and re-queues pending ones.
    pending = await store.record_alert(
        alert("f9", "order-service-db"), topology, now=NOW, window=WINDOW
    )
    assert pending is not None
    restarted = Worker(
        store, lambda: broken, provider="p", model="m", settle_s=600, now=lambda: NOW
    )
    await restarted.recover()
    incident = await store.get_incident(placed[0])
    assert incident is not None and incident["status"] == "failed"
    assert await store.pending() == [(pending[0], NOW)]
    await restarted.stop()


async def test_the_worker_skips_an_incident_already_claimed(
    store: Store, topology: Topology
) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    await store.claim(placed[0])
    never = Broken(FakeProvider([]), FakeTools(), topology.nodes)
    worker = Worker(store, lambda: never, provider="p", model="m", settle_s=0)
    await worker.investigate(placed[0])  # would raise if it ran the investigator


# --- HTTP API ---------------------------------------------------------------


@pytest.fixture
def client(settings: Settings, topology: Topology) -> Iterator[TestClient]:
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
    with TestClient(create_app(settings, investigators_override=chosen)) as test_client:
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


def test_an_alert_becomes_an_investigated_incident(client: TestClient) -> None:
    response = client.post(
        "/alerts",
        json=payload(webhook_alert("w1", "payment-service"), webhook_alert("w2", "redis")),
    )
    assert response.status_code == 202
    first, second = response.json()["incidents"]
    assert first["new"] and not second["new"] and first["id"] == second["id"]

    incident = wait_for_status(client, first["id"])
    assert incident["status"] == "needs_human"
    assert incident["title"] == "payment-service is down"
    diagnosis = incident["investigations"][0]["diagnosis"]
    assert diagnosis["evidence"][0]["verified"] is True

    [listed] = client.get("/incidents").json()
    assert listed["services"] == ["payment-service", "redis"]


def test_a_resolved_alert_for_no_incident_is_accepted_and_skipped(client: TestClient) -> None:
    resolved = webhook_alert("w9", "redis") | {"status": "resolved"}
    response = client.post("/alerts", json=payload(resolved) | {"status": "resolved"})
    assert response.status_code == 202 and response.json() == {"incidents": []}


def test_a_malformed_payload_is_rejected(client: TestClient) -> None:
    assert client.post("/alerts", json={"version": "4", "alerts": []}).status_code == 422


def test_unknown_incident_and_health(client: TestClient) -> None:
    assert client.get(f"/incidents/{UUID(int=1)}").status_code == 404
    assert client.get("/incidents", params={"limit": 0}).status_code == 422
    assert client.get("/health").json() == {"status": "UP"}


def test_investigators_from_settings(topology: Topology) -> None:
    fake = investigators(Settings(llm_provider="fake"), topology)
    assert (fake.provider, fake.model) == ("fake", "smoke-script")
    assert isinstance(fake.new(), Investigator)
    gemini = investigators(Settings(gemini_api_key="g-key"), topology)
    assert (gemini.provider, gemini.model) == ("gemini", "gemini-3.5-flash-lite")
    assert isinstance(gemini.new(), Investigator)
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        investigators(Settings(), topology)
