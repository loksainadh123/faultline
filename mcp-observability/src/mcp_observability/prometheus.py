"""A small async client for Prometheus range queries."""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from mcp_observability.toolkit import ToolCallError


@dataclass(frozen=True)
class RangeSeries:
    labels: dict[str, str]
    # (unix seconds, value); None where Prometheus returned NaN or ±Inf, which JSON can't carry.
    points: list[tuple[float, float | None]]


class PrometheusClient:
    """Opens a client per query: tools are called a few dozen times per incident, so
    pooling would save little and leave a connection pool to close at shutdown."""

    def __init__(
        self,
        base_url: str,
        timeout_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout_s = timeout_s
        self._transport = transport

    async def query_range(
        self, promql: str, start: datetime, end: datetime, step_s: int
    ) -> list[RangeSeries]:
        params = {
            "query": promql,
            "start": f"{start.timestamp():.3f}",
            "end": f"{end.timestamp():.3f}",
            "step": f"{step_s}s",
        }
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout_s, transport=self._transport
            ) as http:
                response = await http.get("/api/v1/query_range", params=params)
        except httpx.TimeoutException:
            raise ToolCallError(f"Prometheus did not answer within {self._timeout_s:g}s") from None
        except httpx.HTTPError as exc:
            raise ToolCallError(f"Prometheus is unreachable ({type(exc).__name__})") from None
        body = _json_or_none(response)
        if response.status_code != 200 or body is None or body.get("status") != "success":
            detail = body.get("error") if body else response.text[:200]
            raise ToolCallError(
                f"Prometheus rejected the query (HTTP {response.status_code}): {detail}"
            )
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


def _json_or_none(response: httpx.Response) -> dict[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _finite(value: str) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None
