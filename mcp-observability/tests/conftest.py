from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from mcp_observability.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
TOPOLOGY_FILE = REPO_ROOT / "topology.yaml"
NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)


def matrix(
    *series: tuple[dict[str, str], Sequence[float | str]], step_s: int = 30
) -> dict[str, Any]:
    """A query_range success body; each series' values start 15 minutes before NOW."""
    start = NOW.timestamp() - 15 * 60
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": labels,
                    "values": [[start + i * step_s, str(v)] for i, v in enumerate(values)],
                }
                for labels, values in series
            ],
        },
    }


class FakePrometheus:
    """Answers /api/v1/query_range from `respond(promql)` and records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Callable[[str], httpx.Response] = lambda _: httpx.Response(
            200, json=matrix(({"job": "x"}, [1, 2, 3]))
        )

    @property
    def queries(self) -> list[str]:
        return [r.url.params["query"] for r in self.requests]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            assert request.url.path == "/api/v1/query_range"
            return self.respond(request.url.params["query"])

        return httpx.MockTransport(handle)


class FakeHttp:
    """Answers each request from the handler registered for its path; records them all."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def params(self, path: str) -> list[dict[str, str]]:
        return [dict(r.url.params) for r in self.requests if r.url.path == path]

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            for prefix, respond in self.routes.items():
                if request.url.path.startswith(prefix):
                    return respond(request)
            return httpx.Response(404, text="no route")

        return httpx.MockTransport(handle)


@pytest.fixture
def http() -> FakeHttp:
    return FakeHttp()


@pytest.fixture
def prometheus() -> FakePrometheus:
    return FakePrometheus()


@pytest.fixture
def settings() -> Settings:
    return Settings(prometheus_url="http://prometheus:9090", topology_file=str(TOPOLOGY_FILE))
