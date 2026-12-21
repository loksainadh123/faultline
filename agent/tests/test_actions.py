"""Remediation proposals: stored with the diagnosis, decided by a human, expired when
stale, and every change in the append-only audit log (real Postgres, see conftest.py)."""

import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient

from incident_agent.app import Investigators, create_app
from incident_agent.config import Settings
from incident_agent.loop import Investigation, Outcome
from incident_agent.remediation import Kind, Proposal
from incident_agent.store import ActionConflictError, Store
from incident_agent.topology import Topology

from conftest import (
    NOW,
    WINDOW,
    alert,
    payload,
    smoke_investigator,
    wait_for_status,
    webhook_alert,
)

FLAGS = Proposal(Kind.UNSET_FLAGS, "payment-service", "turn off", {"new_receipt_format": True})
RESTART = Proposal(Kind.RESTART_SERVICE, "payment-service", "restart")
TTL = timedelta(minutes=30)
CONSOLE = {"X-Faultline-Console": "1"}


async def diagnosed(
    store: Store, topology: Topology, *proposals: Proposal, fingerprint: str = "f1"
) -> tuple[UUID, list[dict[str, Any]]]:
    """An incident with a saved diagnosis and the given proposals; returns its actions."""
    placed = await store.record_alert(
        alert(fingerprint, "payment-service"), topology, now=NOW, window=WINDOW
    )
    assert placed is not None
    result = await smoke_investigator(topology).investigate("alert")
    result.duration_s = 12.0
    await store.save_investigation(
        placed[0], result, provider="fake", model="m", started_at=NOW, proposals=proposals
    )
    incident = await store.get_incident(placed[0])
    assert incident is not None
    return placed[0], incident["actions"]


async def events(store: Store, incident_id: UUID) -> list[tuple[str, str, str]]:
    incident = await store.get_incident(incident_id)
    assert incident is not None
    return [(e["event"], e["actor_kind"], e["actor"]) for e in incident["audit"]]


# --- store ------------------------------------------------------------------


async def test_proposals_are_saved_in_order_with_the_diagnosis(
    store: Store, topology: Topology
) -> None:
    incident_id, actions = await diagnosed(store, topology, FLAGS, RESTART)
    assert [(a["seq"], a["kind"], a["status"]) for a in actions] == [
        (0, "unset_flags", "proposed"),
        (1, "restart_service", "proposed"),
    ]
    first = actions[0]
    assert first["flags"] == {"new_receipt_format": True}
    # Proposed when the investigation finished; decided on within the TTL or never.
    assert first["proposed_at"] == NOW + timedelta(seconds=12)
    assert first["expires_at"] == first["proposed_at"] + TTL
    assert await events(store, incident_id) == [("proposed", "agent", "incident-agent")] * 2
    [listed] = await store.list_incidents(10)
    assert listed["proposed_actions"] == 2


async def test_a_failed_investigation_stores_no_proposals(store: Store, topology: Topology) -> None:
    placed = await store.record_alert(alert("f1", "redis"), topology, now=NOW, window=WINDOW)
    assert placed is not None
    failed = Investigation(Outcome.FAILED, error="boom")
    await store.save_investigation(
        placed[0], failed, provider="p", model="m", started_at=NOW, proposals=[FLAGS]
    )
    incident = await store.get_incident(placed[0])
    assert incident is not None and incident["actions"] == [] and incident["audit"] == []


async def test_an_approval_is_recorded_once(store: Store, topology: Topology) -> None:
    incident_id, [action] = await diagnosed(store, topology, FLAGS)
    later = NOW + timedelta(minutes=5)
    approved = await store.decide(
        action["id"], approve=True, operator="sam", note="looks right", now=later
    )
    assert approved is not None
    assert (approved["status"], approved["decided_by"], approved["decided_at"]) == (
        "approved",
        "sam",
        later,
    )
    assert approved["decision_note"] == "looks right"
    # A second click (or a second operator) cannot decide it again.
    with pytest.raises(ActionConflictError, match="approved") as conflict:
        await store.decide(action["id"], approve=False, operator="kim", note="", now=later)
    assert conflict.value.status == "approved"
    assert await events(store, incident_id) == [
        ("proposed", "agent", "incident-agent"),
        ("approved", "operator", "sam"),
    ]


async def test_a_rejection_is_recorded(store: Store, topology: Topology) -> None:
    incident_id, [action] = await diagnosed(store, topology, RESTART)
    rejected = await store.decide(action["id"], approve=False, operator="kim", note="", now=NOW)
    assert rejected is not None and rejected["status"] == "rejected"
    assert rejected["decision_note"] is None
    incident = await store.get_incident(incident_id)
    assert incident is not None
    assert incident["audit"][-1]["detail"] == {"note": ""}


async def test_a_decision_after_the_expiry_is_refused_and_expires_it(
    store: Store, topology: Topology
) -> None:
    incident_id, [action] = await diagnosed(store, topology, FLAGS)
    too_late = action["expires_at"]
    with pytest.raises(ActionConflictError, match="expired"):
        await store.decide(action["id"], approve=True, operator="sam", note="", now=too_late)
    stored = await store.get_action(action["id"])
    assert stored is not None
    assert (stored["status"], stored["decided_by"]) == ("expired", None)
    incident = await store.get_incident(incident_id)
    assert incident is not None
    assert incident["audit"][-1]["event"] == "expired"
    assert incident["audit"][-1]["detail"] == {"reason": "no decision before the proposal expired"}


async def test_a_decision_after_the_incident_resolved_is_refused(
    store: Store, topology: Topology
) -> None:
    _, [action] = await diagnosed(store, topology, FLAGS)
    resolved = alert("f1", "payment-service", "resolved")
    await store.record_alert(resolved, topology, now=NOW, window=WINDOW)
    with pytest.raises(ActionConflictError, match="expired"):
        await store.decide(action["id"], approve=True, operator="sam", note="", now=NOW)


async def test_deciding_an_unknown_action_returns_none(store: Store) -> None:
    assert await store.decide(UUID(int=7), approve=True, operator="s", note="", now=NOW) is None


async def test_only_undecided_proposals_past_their_expiry_expire(
    store: Store, topology: Topology
) -> None:
    _, [flags, restart] = await diagnosed(store, topology, FLAGS, RESTART)
    await store.decide(restart["id"], approve=True, operator="s", note="", now=NOW)
    assert await store.expire_stale(NOW) == 0  # not yet
    assert await store.expire_stale(flags["expires_at"]) == 1
    statuses = [await store.get_action(a["id"]) for a in (flags, restart)]
    assert [a["status"] for a in statuses if a] == ["expired", "approved"]
    assert await store.expire_stale(flags["expires_at"]) == 0  # nothing left


async def test_proposals_of_a_resolved_incident_expire(store: Store, topology: Topology) -> None:
    incident_id, [action] = await diagnosed(store, topology, FLAGS)
    await store.record_alert(
        alert("f1", "payment-service", "resolved"), topology, now=NOW, window=WINDOW
    )
    assert await store.expire_stale(NOW) == 1
    incident = await store.get_incident(incident_id)
    assert incident is not None
    assert incident["audit"][-1]["detail"] == {"reason": "the incident resolved before a decision"}


async def test_the_audit_log_is_append_only(
    store: Store, topology: Topology, settings: Settings
) -> None:
    await diagnosed(store, topology, FLAGS)
    with psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
    ) as conn:
        for statement in ("UPDATE audit_log SET actor = 'x'", "DELETE FROM audit_log"):
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute(statement)
            conn.rollback()


# --- HTTP API ---------------------------------------------------------------


def investigated(client: TestClient, flags_dir: Path, flags: dict[str, Any]) -> dict[str, Any]:
    (flags_dir / "payment-service.json").write_text(json.dumps(flags))
    response = client.post("/alerts", json=payload(webhook_alert("w1", "payment-service")))
    return wait_for_status(client, response.json()["incidents"][0]["id"])


def test_the_diagnosed_services_flags_are_proposed(client: TestClient, flags_dir: Path) -> None:
    # The smoke script diagnoses payment-service, dependency_down: flags only, no restart.
    incident = investigated(client, flags_dir, {"faultline_test": True})
    [action] = incident["actions"]
    assert (action["kind"], action["service"], action["status"]) == (
        "unset_flags",
        "payment-service",
        "proposed",
    )
    assert action["flags"] == {"faultline_test": True}
    assert [e["event"] for e in incident["audit"]] == ["proposed"]
    [listed] = client.get("/incidents").json()
    assert listed["proposed_actions"] == 1


def test_no_flags_means_no_proposal(client: TestClient, flags_dir: Path) -> None:
    assert investigated(client, flags_dir, {})["actions"] == []


def test_approve_and_reject_over_http(client: TestClient, flags_dir: Path) -> None:
    [action] = investigated(client, flags_dir, {"faultline_test": True})["actions"]
    url = f"/actions/{action['id']}"
    body = {"operator": "sam", "note": "flag from the test"}

    assert client.post(f"{url}/approve", json=body).status_code == 403  # no console header
    bad_name = client.post(f"{url}/approve", json={"operator": "<script>"}, headers=CONSOLE)
    assert bad_name.status_code == 422
    extra = client.post(f"{url}/approve", json=body | {"run": "now"}, headers=CONSOLE)
    assert extra.status_code == 422

    approved = client.post(f"{url}/approve", json=body, headers=CONSOLE)
    assert approved.status_code == 200
    assert (approved.json()["status"], approved.json()["decided_by"]) == ("approved", "sam")

    again = client.post(f"{url}/reject", json=body, headers=CONSOLE)
    assert again.status_code == 409 and again.json()["detail"] == "the action is approved"

    unknown = client.post(f"/actions/{UUID(int=3)}/reject", json=body, headers=CONSOLE)
    assert unknown.status_code == 404


def test_a_request_for_another_host_is_refused(client: TestClient) -> None:
    # DNS rebinding: a page on evil.example resolving to 127.0.0.1 still sends its own Host.
    response = client.get("/incidents", headers={"Host": "evil.example"})
    assert response.status_code == 400


def test_the_agent_expires_proposals_when_the_incident_resolves(
    settings: Settings, topology: Topology, flags_dir: Path, client: TestClient
) -> None:
    # `client` has emptied the tables; this app checks for stale proposals often.
    (flags_dir / "payment-service.json").write_text('{"faultline_test": true}')
    fast = settings.model_copy(update={"flags_dir": str(flags_dir), "expire_every_s": 0.05})
    chosen = Investigators("fake", "smoke-script", lambda: smoke_investigator(topology))
    with TestClient(create_app(fast, investigators_override=chosen)) as app:
        sent = app.post("/alerts", json=payload(webhook_alert("w5", "payment-service")))
        incident_id = sent.json()["incidents"][0]["id"]
        [action] = wait_for_status(app, incident_id)["actions"]
        resolved = webhook_alert("w5", "payment-service") | {"status": "resolved"}
        app.post("/alerts", json=payload(resolved) | {"status": "resolved"})
        deadline = time.monotonic() + 5
        while app.get(f"/incidents/{incident_id}").json()["actions"][0]["status"] != "expired":
            assert time.monotonic() < deadline, "the proposal never expired"
            time.sleep(0.05)
    assert action["status"] == "proposed"
