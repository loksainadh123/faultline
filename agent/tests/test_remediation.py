"""Which remediation is proposed for a diagnosis, and which actions the executor may run."""

import json
from pathlib import Path
from typing import Any

import pytest

from incident_agent.diagnosis import Category, Diagnosis
from incident_agent.remediation import (
    MAX_FLAGS,
    FlagFileError,
    Kind,
    NotAllowedError,
    check,
    propose,
    proposer,
    read_flags,
)


def diagnosis(service: str, category: Category = Category.BAD_DEPLOY) -> Diagnosis:
    return Diagnosis(
        root_cause_service=service,
        category=category,
        confidence=0.8,
        summary="s",
        evidence=[],
        suggested_action="a",
        needs_human=False,
    )


def test_nothing_is_proposed_for_a_dependency_outside_the_shop() -> None:
    assert propose(diagnosis("redis", Category.DEPENDENCY_DOWN), {"x": True}) == []
    assert propose(diagnosis("payment-provider-sim", Category.RESOURCE_EXHAUSTION), {}) == []


def test_nothing_is_proposed_for_a_service_with_no_flags_and_no_exhaustion() -> None:
    assert propose(diagnosis("payment-service", Category.CONFIG_ERROR), {}) == []


def test_the_flags_set_on_the_diagnosed_service_are_proposed_for_turning_off() -> None:
    flags = {"new_receipt_format": True, "inventory_timeout_ms": 5, "Bad-Name": 1}
    [proposal] = propose(diagnosis("payment-service"), flags)
    assert proposal.kind is Kind.UNSET_FLAGS
    assert proposal.service == "payment-service"
    # Sorted, values kept for the human to see, a name the executor would refuse left out.
    assert list(proposal.flags) == ["inventory_timeout_ms", "new_receipt_format"]
    assert proposal.flags["inventory_timeout_ms"] == 5
    assert "inventory_timeout_ms=5, new_receipt_format=true" in proposal.reason


def test_resource_exhaustion_adds_a_restart_after_the_flags() -> None:
    proposals = propose(
        diagnosis("inventory-service", Category.RESOURCE_EXHAUSTION), {"reservation_cache_kb": 256}
    )
    assert [p.kind for p in proposals] == [Kind.UNSET_FLAGS, Kind.RESTART_SERVICE]
    assert proposals[1].flags == {}


def test_at_most_max_flags_are_proposed() -> None:
    flags = {f"flag_{i:02d}": True for i in range(MAX_FLAGS + 3)}
    [proposal] = propose(diagnosis("order-service"), flags)
    assert len(proposal.flags) == MAX_FLAGS
    assert "flag_18" not in proposal.reason
    check(proposal.kind, proposal.service, list(proposal.flags))


@pytest.mark.parametrize(
    ("kind", "service", "flags", "problem"),
    [
        ("delete_database", "order-service", [], "unknown action kind"),
        ("restart_service", "postgres", [], "not a service"),
        ("restart_service", "order-service", ["x"], "takes no flags"),
        ("unset_flags", "order-service", [], "needs 1 to"),
        ("unset_flags", "order-service", ["a"] * (MAX_FLAGS + 1), "needs 1 to"),
        ("unset_flags", "order-service", ["a", "a"], "listed twice"),
        ("unset_flags", "order-service", ["../etc"], "not a flag name"),
    ],
)
def test_check_refuses_what_the_executor_may_not_run(
    kind: str, service: str, flags: list[str], problem: str
) -> None:
    with pytest.raises(NotAllowedError, match=problem):
        check(kind, service, flags)


def test_check_returns_the_kind_of_an_allowed_action() -> None:
    assert check("restart_service", "inventory-service", []) is Kind.RESTART_SERVICE
    assert check("unset_flags", "order-service", ["order_events_v2"]) is Kind.UNSET_FLAGS


def write(directory: Path, service: str, content: Any) -> None:
    (directory / f"{service}.json").write_text(
        content if isinstance(content, str) else json.dumps(content)
    )


def test_read_flags(tmp_path: Path) -> None:
    assert read_flags(tmp_path, "order-service") == {}  # no file: nothing set
    write(tmp_path, "order-service", {"order_events_v2": True})
    assert read_flags(tmp_path, "order-service") == {"order_events_v2": True}
    write(tmp_path, "payment-service", "[1]")
    with pytest.raises(FlagFileError, match="JSON object"):
        read_flags(tmp_path, "payment-service")
    write(tmp_path, "inventory-service", "{not json")
    with pytest.raises(FlagFileError, match="cannot read"):
        read_flags(tmp_path, "inventory-service")
    # The name comes from the model, so it never becomes a path unless it is ours.
    with pytest.raises(FlagFileError, match="no flags file"):
        read_flags(tmp_path, "../../etc/passwd")


def test_the_proposer_reads_the_diagnosed_services_flags(tmp_path: Path) -> None:
    write(tmp_path, "notification-service", {"digest_batching": True})
    build = proposer(tmp_path)
    [proposal] = build(diagnosis("notification-service", Category.CONSUMER_STALL))
    assert proposal.flags == {"digest_batching": True}
    assert build(diagnosis("redis", Category.DEPENDENCY_DOWN)) == []


def test_an_unreadable_flags_file_proposes_no_flag_change(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path, "inventory-service", "{broken")
    [proposal] = proposer(tmp_path)(diagnosis("inventory-service", Category.RESOURCE_EXHAUSTION))
    assert proposal.kind is Kind.RESTART_SERVICE
    assert "flags not read" in caplog.text


def test_without_a_flags_directory_only_restarts_are_proposed() -> None:
    build = proposer(None)
    assert build(diagnosis("order-service", Category.BAD_DEPLOY)) == []
    [proposal] = build(diagnosis("order-service", Category.RESOURCE_EXHAUSTION))
    assert proposal.kind is Kind.RESTART_SERVICE
