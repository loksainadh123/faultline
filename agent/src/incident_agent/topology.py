"""The parts of topology.yaml the agent uses: node names and who is next to whom.

The MCP tool server validates the file in full (and serves it to the model); the agent
reads only node names, dependency edges and Kafka topics, so new fields in the file do
not break it.
"""

from collections import defaultdict
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class _Dependency(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    target: str


class _Node(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    depends_on: tuple[_Dependency, ...] = ()
    produces: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()


class _File(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    nodes: dict[str, _Node] = Field(min_length=1)


class Topology:
    def __init__(self, nodes: dict[str, _Node]) -> None:
        self.nodes = tuple(sorted(nodes))
        adjacent: dict[str, set[str]] = defaultdict(set)
        for name, node in nodes.items():
            for dependency in node.depends_on:
                adjacent[name].add(dependency.target)
                adjacent[dependency.target].add(name)
        # A service that consumes a topic is next to the services that produce it: a
        # stalled producer shows up as missing work in its consumers.
        for name, node in nodes.items():
            for other, peer in nodes.items():
                if other != name and set(node.produces) & set(peer.consumes):
                    adjacent[name].add(other)
                    adjacent[other].add(name)
        self._adjacent = {name: frozenset(peers) for name, peers in adjacent.items()}

    def neighbors(self, node: str) -> frozenset[str]:
        """Nodes one dependency edge or one shared topic away; empty if unknown."""
        return self._adjacent.get(node, frozenset())

    def related(self, a: str, b: str) -> bool:
        return a == b or b in self.neighbors(a)


def load_topology(path: Path) -> Topology:
    return Topology(_File.model_validate(yaml.safe_load(path.read_text())).nodes)
