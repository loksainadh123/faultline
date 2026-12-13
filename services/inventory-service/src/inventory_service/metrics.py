"""Prometheus metrics, scraped from GET /metrics.

Names and buckets match the Java services where the meaning is the same
(http_server_requests_seconds, container_memory_*), so one dashboard query covers every
service. Metrics live in the process-wide default registry: one service per process.
"""

import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from psycopg_pool import AsyncConnectionPool

# Same boundaries as the Java services' SLO buckets, including 0.3 s for the p99 SLO.
LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0)

HTTP_REQUESTS = Histogram(
    "http_server_requests_seconds",
    "HTTP requests handled, by route template",
    ["method", "uri", "status", "outcome"],
    buckets=LATENCY_BUCKETS,
)
MESSAGES = Counter(
    "consumer_messages",
    "Kafka messages handled; outcome is success, invalid (skipped) or error (will retry)",
    ["topic", "outcome"],
)
MESSAGE_SECONDS = Histogram(
    "consumer_message_handling_seconds",
    "Time to handle one Kafka message, retries included",
    ["topic"],
    buckets=LATENCY_BUCKETS,
)
CONSUMER_RUNNING = Gauge(
    "consumer_running",
    "1 while the Kafka consumer task runs, 0 after it died (the service then reports DOWN)",
)


def _outcome(status: int) -> str:
    if status >= 500:
        return "SERVER_ERROR"
    if status >= 400:
        return "CLIENT_ERROR"
    return "SUCCESS"


def instrument_app(app: FastAPI) -> None:
    """Times every request and serves /metrics."""

    @app.middleware("http")
    async def record(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        # The route template (/reservations), not the raw path: a path with IDs in it would
        # create a new time series per ID.
        route = request.scope.get("route")
        uri = getattr(route, "path", "UNKNOWN")
        HTTP_REQUESTS.labels(
            request.method, uri, str(response.status_code), _outcome(response.status_code)
        ).observe(time.perf_counter() - start)
        return response

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


class PoolCollector(Collector):
    """Connection-pool usage, read from psycopg_pool's own stats at scrape time."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    def collect(self) -> Iterator[Metric]:
        stats = self.pool.get_stats()
        size = stats.get("pool_size", 0)
        available = stats.get("pool_available", 0)
        values = {
            "db_pool_connections_max": (
                "Most connections the pool may open",
                stats.get("pool_max", 0),
            ),
            "db_pool_connections_active": ("Connections in use", size - available),
            "db_pool_connections_idle": ("Open connections not in use", available),
            "db_pool_connections_pending": (
                "Callers waiting for a connection",
                stats.get("requests_waiting", 0),
            ),
        }
        for name, (doc, value) in values.items():
            yield GaugeMetricFamily(name, doc, value=value)


class ContainerMemoryCollector(Collector):
    """The container's working set and memory limit from its cgroup (v2), as in the Java
    services. The working set is memory.current minus inactive_file: page cache the kernel
    reclaims before it resorts to the OOM killer, which raw usage would count. Outside a
    container (tests on a laptop) the files don't exist and nothing is reported."""

    def __init__(self, cgroup_dir: Path = Path("/sys/fs/cgroup")) -> None:
        self.usage_file = cgroup_dir / "memory.current"
        self.stat_file = cgroup_dir / "memory.stat"
        self.limit_file = cgroup_dir / "memory.max"

    def collect(self) -> Iterator[Metric]:
        usage = _read(self.usage_file)
        if usage is None:
            return
        yield GaugeMetricFamily(
            "container_memory_working_set_bytes",
            "Memory this container's cgroup uses, minus reclaimable page cache",
            value=max(0.0, usage - self._inactive_file()),
        )
        limit = _read(self.limit_file)
        if limit is not None:
            yield GaugeMetricFamily(
                "container_memory_limit_bytes", "This container's cgroup memory limit", value=limit
            )

    def _inactive_file(self) -> float:
        """0 when memory.stat can't be read: the gauge then over-reports instead of vanishing."""
        try:
            for line in self.stat_file.read_text().splitlines():
                key, _, value = line.partition(" ")
                if key == "inactive_file":
                    return float(value)
        except (OSError, ValueError):
            pass
        return 0.0


def _read(file: Path) -> float | None:
    """None when unreadable, malformed or unlimited ("max")."""
    try:
        value = file.read_text().strip()
        return None if value == "max" else float(value)
    except (OSError, ValueError):
        return None


_registered: dict[str, Collector] = {}


def register_collectors(pool: AsyncConnectionPool) -> None:
    """Points the scrape-time collectors at this app's pool. Registered once per process; a
    second app (tests create several) only swaps the pool."""
    pool_collector = _registered.get("pool")
    if isinstance(pool_collector, PoolCollector):
        pool_collector.pool = pool
        return
    _registered["pool"] = PoolCollector(pool)
    _registered["memory"] = ContainerMemoryCollector()
    for collector in _registered.values():
        REGISTRY.register(collector)
