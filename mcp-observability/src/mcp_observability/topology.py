"""The shop's static dependency graph (topology.yaml) and the `get_service_topology` tool."""

from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mcp_observability.toolkit import ToolOutput


class Service(StrEnum):
    """The application services: the only values tools accept as `service`.

    An enum rather than a free string so the model cannot steer a query at
    anything else; test_topology.py checks it matches topology.yaml.
    """

    ORDER = "order-service"
    PAYMENT = "payment-service"
    INVENTORY = "inventory-service"
    NOTIFICATION = "notification-service"


class ConsumerGroup(StrEnum):
    """Kafka consumer groups; each service consumes under its own name."""

    ORDER = "order-service"
    PAYMENT = "payment-service"
    INVENTORY = "inventory-service"
    NOTIFICATION = "notification-service"


class Dependency(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: str
    via: Literal["http", "postgres", "redis", "kafka"]
    purpose: str


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["service", "external", "database", "cache", "broker"]
    runtime: Literal["java", "python"] | None = None
    description: str
    depends_on: tuple[Dependency, ...] = ()
    produces: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()


class Topology(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nodes: dict[str, Node] = Field(min_length=1)

    @model_validator(mode="after")
    def _edges_are_consistent(self) -> "Topology":
        produced = {topic for node in self.nodes.values() for topic in node.produces}
        for name, node in self.nodes.items():
            for dep in node.depends_on:
                if dep.target not in self.nodes:
                    raise ValueError(f"{name} depends on unknown node {dep.target!r}")
                if dep.target == name:
                    raise ValueError(f"{name} depends on itself")
            for topic in node.consumes:
                if topic not in produced:
                    raise ValueError(f"{name} consumes {topic!r}, which nothing produces")
        return self


def load_topology(path: str | Path) -> Topology:
    with open(path, encoding="utf-8") as f:
        return Topology.model_validate(yaml.safe_load(f))


class Edge(BaseModel):
    source: str
    target: str
    via: str
    purpose: str


class TopicFlow(BaseModel):
    topic: str
    producers: list[str]
    consumers: list[str]


class TopologyResult(ToolOutput):
    nodes: dict[str, Node]
    # "source depends on target": an outage in `target` can surface as symptoms in `source`.
    edges: list[Edge]
    topics: list[TopicFlow]


def topology_result(topology: Topology) -> TopologyResult:
    """Flatten the graph into the shapes a model reasons about: edges and topic flows."""
    edges = [
        Edge(source=name, target=dep.target, via=dep.via, purpose=dep.purpose)
        for name, node in topology.nodes.items()
        for dep in node.depends_on
    ]
    topic_names = sorted(
        {t for node in topology.nodes.values() for t in (*node.produces, *node.consumes)}
    )
    topics = [
        TopicFlow(
            topic=topic,
            producers=sorted(n for n, node in topology.nodes.items() if topic in node.produces),
            consumers=sorted(n for n, node in topology.nodes.items() if topic in node.consumes),
        )
        for topic in topic_names
    ]
    return TopologyResult(nodes=dict(topology.nodes), edges=edges, topics=topics)
