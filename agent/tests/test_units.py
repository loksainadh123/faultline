"""Topology, alert parsing, grouping, settings and the smoke script: no database."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from incident_agent.alerts import Alert, AlertmanagerPayload, describe
from incident_agent.config import Settings
from incident_agent.grouping import Join, New, OpenIncident, Repeat, place
from incident_agent.llm.fake import FakeProvider
from incident_agent.loop import Budget, Investigator, Outcome
from incident_agent.prompts import SYSTEM_PROMPT, system_prompt
from incident_agent.smoke import smoke_script
from incident_agent.topology import Topology, load_topology

from conftest import FakeTools

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=15)


def alert(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "firing",
        "labels": {"alertname": "HighErrorRate", "job": "payment-service", "severity": "critical"},
        "annotations": {"summary": "payment-service: 46% of HTTP requests fail"},
        "startsAt": "2026-12-15T11:58:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus:9090/graph",
        "fingerprint": "a1b2c3",
    }
    body.update(changes)
    return body


# --- topology ---------------------------------------------------------------


def test_neighbors_follow_dependencies_and_topics(topology: Topology) -> None:
    payment = topology.neighbors("payment-service")
    assert {"redis", "payment-service-db", "inventory-service", "payment-provider-sim"} <= payment
    # order-service produces orders.created, which payment-service consumes.
    assert "order-service" in payment
    # Both only consume payments.*: no edge between them.
    assert "inventory-service" not in topology.neighbors("order-service")
    assert topology.neighbors("redis") == {"payment-service"}


def test_related_and_unknown_nodes(topology: Topology) -> None:
    assert topology.related("redis", "redis")
    assert topology.related("redis", "payment-service")
    assert not topology.related("redis", "order-service")
    assert topology.neighbors("mainframe") == frozenset()
    assert "redis" in topology.nodes and "payment-service" in topology.nodes


def test_extra_fields_in_the_topology_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "topology.yaml"
    path.write_text("version: 2\nnodes:\n  a: {depends_on: [{target: b, via: http}], owner: x}\n")
    assert load_topology(path).neighbors("b") == {"a"}


# --- alerts -----------------------------------------------------------------


def test_parses_an_alertmanager_payload() -> None:
    payload = AlertmanagerPayload.model_validate(
        {"version": "4", "status": "firing", "receiver": "agent", "alerts": [alert()]}
    )
    [parsed] = payload.alerts
    assert parsed.name == "HighErrorRate"
    assert parsed.service == "payment-service"
    assert parsed.starts_at == datetime(2026, 12, 15, 11, 58, tzinfo=UTC)


@pytest.mark.parametrize(
    ("labels", "service"),
    [
        ({"service": "redis", "job": "x"}, "redis"),
        ({"job": "order-service"}, "order-service"),
        ({}, "unknown"),
    ],
)
def test_the_service_comes_from_the_labels(labels: dict[str, str], service: str) -> None:
    assert Alert.model_validate(alert(labels=labels)).service == service


def test_rejects_another_payload_version() -> None:
    with pytest.raises(ValidationError):
        AlertmanagerPayload.model_validate({"version": "3", "status": "firing", "alerts": []})


def test_describes_alerts_for_the_model() -> None:
    first = Alert.model_validate(alert())
    second = Alert.model_validate(alert(labels={}, annotations={}, fingerprint="d4"))
    assert describe([first, second]) == (
        "alert: HighErrorRate (firing)\nservice: payment-service\nseverity: critical\n"
        "started: 2026-12-15T11:58:00+00:00\n"
        "summary: payment-service: 46% of HTTP requests fail\n\n"
        "alert: unnamed (firing)\nservice: unknown\nseverity: unknown\n"
        "started: 2026-12-15T11:58:00+00:00"
    )


# --- grouping ---------------------------------------------------------------


FIRED = NOW - timedelta(minutes=2)


def incident(*services: str, fingerprints: tuple[str, ...] = (), age_min: int = 1) -> OpenIncident:
    return OpenIncident(
        uuid4(),
        frozenset(services),
        dict.fromkeys(fingerprints, FIRED),
        NOW - timedelta(minutes=age_min),
    )


def test_a_known_fingerprint_is_a_repeat(topology: Topology) -> None:
    known = incident("order-service", fingerprints=("f1",), age_min=600)
    placement = place("order-service", "f1", FIRED, [known], topology, now=NOW, window=WINDOW)
    assert placement == Repeat(known.id)
    # A late notification of an even earlier firing changes nothing either.
    earlier = FIRED - timedelta(minutes=5)
    assert place("order-service", "f1", earlier, [known], topology, now=NOW, window=WINDOW) == (
        Repeat(known.id)
    )


def test_a_new_firing_of_a_known_alert_is_placed_afresh(topology: Topology) -> None:
    # The incident never heard that its alert resolved (the stack was stopped).
    stale = incident("order-service", fingerprints=("f1",), age_min=600)
    refired = NOW - timedelta(seconds=30)
    assert place("order-service", "f1", refired, [stale], topology, now=NOW, window=WINDOW) == (
        New()
    )
    # Within the window it rejoins its incident instead.
    recent = incident("order-service", fingerprints=("f1",), age_min=5)
    assert place("order-service", "f1", refired, [recent], topology, now=NOW, window=WINDOW) == (
        Join(recent.id)
    )


def test_a_neighbor_joins_the_most_recent_related_incident(topology: Topology) -> None:
    older = incident("payment-service", age_min=10)
    newer = incident("redis", age_min=2)
    unrelated = incident("order-service-db", age_min=1)
    placement = place(
        "payment-service", "f9", NOW, [older, newer, unrelated], topology, now=NOW, window=WINDOW
    )
    assert placement == Join(newer.id)


def test_an_unrelated_or_stale_incident_is_not_joined(topology: Topology) -> None:
    unrelated = incident("notification-service", age_min=1)
    stale = incident("payment-service", age_min=16)
    assert place("redis", "f9", NOW, [unrelated, stale], topology, now=NOW, window=WINDOW) == New()


# --- settings ---------------------------------------------------------------


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("MAX_STEPS", "4")
    monkeypatch.setenv("APPLY_VERIFICATION", "false")
    monkeypatch.setenv("WALL_CLOCK_S", "90")
    settings = Settings.from_env()
    assert settings.llm_provider == "anthropic"
    assert settings.apply_verification is False
    assert settings.budget() == Budget(max_steps=4, max_tokens=150_000, wall_clock_s=90)


def test_a_bad_setting_stops_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(ValidationError):
        Settings.from_env()


def test_keys_are_not_shown_in_settings() -> None:
    assert "secret-value" not in repr(Settings(gemini_api_key="secret-value"))


# --- smoke script -----------------------------------------------------------


async def test_the_smoke_script_submits_verified_evidence(topology: Topology) -> None:
    tools = FakeTools({"get_service_topology": '{"nodes":{"payment-service":{}}}'})
    agent = Investigator(FakeProvider(smoke_script()), tools, topology.nodes)
    result = await agent.investigate("alert")
    assert result.outcome is Outcome.DIAGNOSED
    assert result.verification is not None and result.verification.unverified == 0
    assert result.diagnosis is not None and result.diagnosis.needs_human


def test_the_deployed_prompt_is_the_full_variant() -> None:
    assert system_prompt(tools=True, runbooks=True, reasoning=True, checked=True) == SYSTEM_PROMPT
    assert (
        "get_service_topology" in SYSTEM_PROMPT and "search the runbooks" in SYSTEM_PROMPT.lower()
    )
    assert "Code checks each quote" in SYSTEM_PROMPT


def test_variant_prompts_leave_out_what_the_variant_lacks() -> None:
    plain = system_prompt(reasoning=False, checked=False)
    assert "get_service_topology" not in plain and "red herrings" not in plain
    assert "Code checks each quote" not in plain
    assert "Search the runbooks" in plain
    no_runbooks = system_prompt(runbooks=False, reasoning=False, checked=False)
    assert "runbook" not in no_runbooks.lower()
    alone = system_prompt(tools=False)
    assert "no tools" in alone and "Leave evidence empty" in alone
    assert "tool_call_id" not in alone
