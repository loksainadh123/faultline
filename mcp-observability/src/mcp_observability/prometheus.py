"""A small async client for Prometheus range queries."""

import math
from dataclasses import dataclass
from datetime import datetime

import httpx

from mcp_observability.http_json import Backend
from mcp_observability.toolkit import ToolCallError


@dataclass(frozen=True)
class RangeSeries:
    labels: dict[str, str]
    # (unix seconds, value); None where Prometheus returned NaN or ±Inf, which JSON can't carry.
    points: list[tuple[float, float | None]]


class PrometheusClient:
    def __init__(
        self,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._backend = Backend("Prometheus", base_url, timeout_s, transport)

    async def query_range(
        self, promql: str, start: datetime, end: datetime, step_s: int
    ) -> list[RangeSeries]:
        body = await self._backend.get_json(
            "/api/v1/query_range",
            {
                "query": promql,
                "start": f"{start.timestamp():.3f}",
                "end": f"{end.timestamp():.3f}",
                "step": f"{step_s}s",
            },
        )
        if not isinstance(body, dict) or body.get("status") != "success":
            raise ToolCallError(f"Prometheus answered without success: {str(body)[:200]}")
        data = body["data"]
        if data.get("resultType") != "matrix":
            kind = data.get("resultType")
            raise ToolCallError(f"Prometheus returned {kind!r}, expected a matrix")
        return [
            RangeSeries(
                labels=dict(item["metric"]),
                points=[(float(ts), _finite(value)) for ts, value in item["values"]],
            )
            for item in data["result"]
        ]


def _finite(value: str) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None
