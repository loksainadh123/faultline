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


def compose(root: Path) -> list[str]:
    """``docker compose`` as `make up-chaos` runs it: same project, files and profiles, so
    every command reaches the running stack. (chaos is needed too: the chaos file's services
    depend on toxiproxy, which only that profile defines.)"""
    return [
        "docker", "compose", "--project-directory", str(root),
        "-f", str(root / "docker-compose.yml"),
        "-f", str(root / "docker-compose.chaos.yml"),
        "--profile", "core", "--profile", "obs", "--profile", "chaos",
    ]  # fmt: skip


class Services:
    """Deploys, rollbacks and restarts of the app services."""

    def __init__(self, root: Path, run: Run = _run) -> None:
        self._root = root
        self._run = run

    def deploy(self, service: str, version: str, flags: dict[str, bool | int]) -> None:
        args = [str(self._root / "scripts" / "deploy.sh"), service, version]
        for name, value in flags.items():
            args += ["--flag", f"{name}={str(value).lower()}"]
        self._check(args, f"deploy of {service}")

    def rollback(self, service: str, flags: frozenset[str]) -> None:
        """A new deploy without the flags. Its version is deploy.sh's default, the checked-out
        commit, like a rollback to what is in git."""
        args = [str(self._root / "scripts" / "deploy.sh"), service]
        for name in sorted(flags):
            args += ["--unset-flag", name]
        self._check(args, f"rollback of {service}")

    def restart(self, service: str) -> None:
        self._check([*compose(self._root), "restart", service], f"restart of {service}")

    def _check(self, args: list[str], what: str) -> None:
        result = self._run(args)
        if result.returncode != 0:
            raise RuntimeError(f"{what} failed: {(result.stderr or result.stdout).strip()}")


class LoadGenerator:
    """The Compose load-generator (k6), run in the background for as long as a scenario runs,
    in the same project and network as the stack it loads."""

    NAME = "faultline-chaos-load"

    def __init__(self, root: Path, run: Run = _run) -> None:
        self._root = root
        self._run = run

    def start(self, rate: int) -> None:
        self.stop()  # a leftover from a killed run would double the load
        args = [
            *compose(self._root),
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
