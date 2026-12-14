from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from mcp_observability.topology import (
    ConsumerGroup,
    Service,
    Topology,
    load_topology,
    topology_result,
)

from conftest import REPO_ROOT, TOPOLOGY_FILE


@pytest.fixture(scope="module")
def topology() -> Topology:
    return load_topology(TOPOLOGY_FILE)


def test_the_service_enum_lists_exactly_the_application_services(topology: Topology) -> None:
    services = {name for name, node in topology.nodes.items() if node.kind == "service"}
    assert {s.value for s in Service} == services


def test_the_consumer_group_enum_lists_exactly_the_consuming_services(topology: Topology) -> None:
    consumers = {name for name, node in topology.nodes.items() if node.consumes}
    assert {g.value for g in ConsumerGroup} == consumers


def test_every_scenario_root_cause_is_a_node(topology: Topology) -> None:
    # A diagnosis names a node from this graph; the eval compares it to the ground truth.
    scenarios = sorted((REPO_ROOT / "chaos" / "scenarios").glob("*.yaml"))
    assert scenarios
    for path in scenarios:
        root = yaml.safe_load(path.read_text())["ground_truth"]["root_cause_service"]
        assert root in topology.nodes, f"{path.name}: {root} is not in topology.yaml"


def test_every_compose_service_the_graph_names_exists() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())["services"]
    graph = load_topology(TOPOLOGY_FILE)
    # Databases are logical: one Postgres container holds them all.
    containers = {n for n, node in graph.nodes.items() if node.kind != "database"}
    assert containers <= set(compose), containers - set(compose)


def test_result_lists_edges_and_topic_flows(topology: Topology) -> None:
    result = topology_result(topology)
    edges = {(e.source, e.target) for e in result.edges}
    assert ("payment-service", "redis") in edges
    assert ("payment-service", "payment-provider-sim") in edges
    flows = {t.topic: t for t in result.topics}
    assert flows["orders.created"].producers == ["order-service"]
    assert flows["orders.created"].consumers == ["payment-service"]
    assert flows["payments.succeeded"].consumers == [
        "inventory-service",
        "notification-service",
        "order-service",
    ]
    assert flows["payments.dlq"].consumers == []


def _graph(**nodes: dict[str, Any]) -> dict[str, Any]:
    return {"nodes": {name: {"description": "d", **node} for name, node in nodes.items()}}


@pytest.mark.parametrize(
    ("graph", "message"),
    [
        (
            _graph(
                a={
                    "kind": "service",
                    "depends_on": [{"target": "b", "via": "http", "purpose": "p"}],
                }
            ),
            "unknown node 'b'",
        ),
        (
            _graph(
                a={
                    "kind": "service",
                    "depends_on": [{"target": "a", "via": "http", "purpose": "p"}],
                }
            ),
            "depends on itself",
        ),
        (_graph(a={"kind": "service", "consumes": ["t"]}), "nothing produces"),
        (_graph(a={"kind": "service", "owner": "x"}), "Extra inputs"),
        (_graph(a={"kind": "queue"}), "kind"),
        ({"nodes": {}}, "at least 1"),
    ],
)
def test_inconsistent_graphs_are_rejected(graph: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Topology.model_validate(graph)


def test_load_topology_reads_yaml(tmp_path: Path) -> None:
    path = tmp_path / "t.yaml"
    path.write_text("nodes:\n  a: {kind: cache, description: d}\n")
    assert load_topology(path).nodes["a"].kind == "cache"
