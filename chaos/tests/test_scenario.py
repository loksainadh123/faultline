import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from chaos.scenario import AddToxic, Scenario, ScenarioError, load_scenarios

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "chaos" / "scenarios"


def valid() -> dict[str, Any]:
    return {
        "id": "db-slow",
        "description": "slow database",
        "inject": [
            {
                "action": "add_toxic",
                "proxy": "orders-db",
                "name": "slow",
                "type": "latency",
                "attributes": {"latency": 100},
            },
            {"action": "set_flags", "service": "inventory-service", "flags": {"a": True, "b": 3}},
        ],
        "revert": [
            {"action": "unset_flags", "service": "inventory-service", "flags": ["b", "a"]},
            {"action": "remove_toxic", "proxy": "orders-db", "name": "slow"},
        ],
        "ground_truth": {
            "root_cause_service": "order-service-db",
            "category": "dependency_latency",
            "expected_signals": ["p99_latency"],
        },
    }


def test_every_scenario_file_loads_and_is_named_after_its_id() -> None:
    scenarios = load_scenarios(SCENARIOS)
    assert len(scenarios) >= 4
    assert all((SCENARIOS / f"{sid}.yaml").exists() for sid in scenarios)


def test_the_red_herring_scenarios_name_their_herring() -> None:
    herrings = {
        sid: s.ground_truth.red_herring
        for sid, s in load_scenarios(SCENARIOS).items()
        if s.ground_truth.red_herring
    }
    assert herrings == {
        "red-herring-deploy": "notification-service",
        "red-herring-warnings": "inventory-service",
    }


def test_every_proxy_a_scenario_uses_exists_in_toxiproxy_config() -> None:
    configured = {
        p["name"] for p in json.loads((ROOT / "infra/toxiproxy/toxiproxy.json").read_text())
    }
    used = {
        action.proxy
        for scenario in load_scenarios(SCENARIOS).values()
        for action in scenario.inject
        if hasattr(action, "proxy")
    }
    assert used <= configured


def test_a_valid_scenario_loads_with_reverts_in_any_order() -> None:
    scenario = Scenario.model_validate(valid())
    assert isinstance(scenario.inject[0], AddToxic)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(unknown=1), "Extra inputs"),
        (lambda d: d["ground_truth"].update(category="cosmic_rays"), "category"),
        (lambda d: d["ground_truth"].update(expected_signals=["vibes"]), "expected_signals"),
        (lambda d: d["ground_truth"].update(expected_signals=[]), "expected_signals"),
        (
            lambda d: d["ground_truth"].update(expected_signals=["p99_latency", "p99_latency"]),
            "twice",
        ),
        (
            lambda d: d["ground_truth"].update(red_herring="order-service-db"),
            "red_herring is the root cause",
        ),
        (lambda d: d["inject"][1]["flags"].update(c="yes"), "flags"),
        (lambda d: d["inject"][1]["flags"].update(Bad=True), "flags"),
        (lambda d: d["inject"][0]["attributes"].update(rate=5), "attributes"),
        # revert must undo exactly what inject does
        (lambda d: d["revert"].pop(), "undo exactly"),
        (lambda d: d["revert"][0].update(flags=["a"]), "undo exactly"),
        (
            lambda d: d["revert"].append({"action": "enable_proxy", "proxy": "redis"}),
            "undo exactly",
        ),
        (lambda d: d["revert"].append(dict(d["revert"][1])), "undo exactly"),
        # a deploy with flags is undone by a rollback of the same flags
        (
            lambda d: d["inject"].append(
                {
                    "action": "deploy",
                    "service": "payment-service",
                    "version": "2.0",
                    "flags": {"x": 1},
                }
            ),
            "undo exactly",
        ),
        (
            lambda d: d["inject"].append(
                {"action": "deploy", "service": "payment-service", "version": "a b"}
            ),
            "version",
        ),
        # a restart must come after the flags are gone
        (
            lambda d: (
                d["inject"].append({"action": "needs_restart", "service": "inventory-service"}),
                d["revert"].insert(0, {"action": "restart", "service": "inventory-service"}),
            ),
            "restart steps must come last",
        ),
        # a revert step can't be used to inject, nor the other way round
        (lambda d: d["inject"].append({"action": "enable_proxy", "proxy": "redis"}), "inject"),
        (lambda d: d["revert"].append({"action": "disable_proxy", "proxy": "redis"}), "revert"),
    ],
)
def test_rejects(change: Any, message: str) -> None:
    data = valid()
    change(data)
    with pytest.raises(ValidationError, match=message):
        Scenario.model_validate(data)


def test_a_deploy_without_flags_needs_no_revert_step() -> None:
    data = valid()
    data["inject"].insert(
        0, {"action": "deploy", "service": "notification-service", "version": "1.9.2"}
    )
    Scenario.model_validate(data)


def test_a_deploy_with_flags_is_undone_by_a_rollback_and_restarts_go_last() -> None:
    data = valid()
    data["inject"] += [
        {"action": "deploy", "service": "payment-service", "version": "2.0", "flags": {"x": 1}},
        {"action": "needs_restart", "service": "inventory-service"},
    ]
    data["revert"] += [
        {"action": "rollback", "service": "payment-service", "flags": ["x"]},
        {"action": "restart", "service": "inventory-service"},
    ]
    Scenario.model_validate(data)


def test_a_file_whose_id_differs_from_its_name_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "other-name.yaml").write_text(json.dumps(valid()))
    with pytest.raises(ScenarioError, match="must match the file name"):
        load_scenarios(tmp_path)


def test_a_broken_file_names_itself(tmp_path: Path) -> None:
    (tmp_path / "db-slow.yaml").write_text("id: [unclosed")
    with pytest.raises(ScenarioError, match="db-slow.yaml"):
        load_scenarios(tmp_path)
