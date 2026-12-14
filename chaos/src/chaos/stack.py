"""The running stack as the injector sees it: readiness, traffic, and the load generator."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx

from chaos.clients import PrometheusClient, ready

READY_URLS = {
    "order-service": "http://127.0.0.1:8081/health/ready",
    "payment-service": "http://127.0.0.1:8082/health/ready",
    "inventory-service": "http://127.0.0.1:8083/health/ready",
    "notification-service": "http://127.0.0.1:8084/health/ready",
    "payment-provider-sim": "http://127.0.0.1:8085/health/ready",
}

# Orders are arriving: without traffic most faults show no symptom at all.
TRAFFIC_QUERY = (
    'sum(rate(http_server_requests_seconds_count{job="order-service", uri="/orders",'
    ' method="POST"}[1m])) > 0'
)


def not_ready(http: httpx.Client) -> list[str]:
    return [service for service, url in READY_URLS.items() if not ready(http, url)]


def has_traffic(prometheus: PrometheusClient) -> bool:
    return bool(prometheus.query(TRAFFIC_QUERY))


Run = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False)


class LoadGenerator:
    """The Compose load-generator (k6), run in the background for as long as a scenario runs.

    Started with both Compose files, like `make up-chaos`, so it joins the same project and
    network as the stack it loads.
    """

    NAME = "faultline-chaos-load"

    def __init__(self, root: Path, run: Run = _run) -> None:
        self._root = root
        self._run = run

    def start(self, rate: int) -> None:
        self.stop()  # a leftover from a killed run would double the load
        args = [
            "docker", "compose", "--project-directory", str(self._root),
            "-f", str(self._root / "docker-compose.yml"),
            "-f", str(self._root / "docker-compose.chaos.yml"),
            # chaos too: the chaos file's services depend on toxiproxy, which only it defines.
            "--profile", "core", "--profile", "chaos",
            "run", "-d", "--rm", "--no-deps", "--name", self.NAME,
            # Longer than any run; stop() ends it.
            "-e", f"RATE={rate}", "-e", "DURATION=3h",
            "load-generator",
        ]  # fmt: skip
        result = self._run(args)
        if result.returncode != 0:
            raise RuntimeError(f"could not start the load generator: {result.stderr.strip()}")

    def stop(self) -> None:
        result = self._run(["docker", "rm", "-f", self.NAME])
        if result.returncode != 0 and "No such container" not in result.stderr:
            raise RuntimeError(f"could not stop the load generator: {result.stderr.strip()}")
