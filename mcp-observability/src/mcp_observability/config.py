"""Settings read from the environment. Defaults target a locally running `make up-obs`."""

import os

from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prometheus_url: str = "http://localhost:9090"
    loki_url: str = "http://localhost:3100"
    tempo_url: str = "http://localhost:3200"
    # Static dependency graph of the shop (repository root); Compose mounts it read-only.
    topology_file: str = "../topology.yaml"
    # Every tool call is cut off after this long, whatever it is waiting for.
    tool_timeout_s: float = Field(default=10.0, gt=0, le=60)
    # Each backend request gets less than the whole call, so a slow backend surfaces as
    # its own error message instead of the generic tool timeout.
    http_timeout_s: float = Field(default=8.0, gt=0, le=60)
    # JSON size of a tool's result object; longer results are cut and flagged. The wire
    # carries it twice (structured content, plus a text copy for older clients), so the
    # logged result_bytes is larger.
    max_result_bytes: int = Field(default=16_384, ge=1_024, le=262_144)
    # Host header values the HTTP transport accepts (DNS rebinding protection).
    allowed_hosts: tuple[str, ...] = ("localhost:8087", "127.0.0.1:8087")

    @classmethod
    def from_env(cls) -> "Settings":
        defaults = cls()
        hosts = os.environ.get("MCP_ALLOWED_HOSTS")
        return cls(
            prometheus_url=os.environ.get("PROMETHEUS_URL", defaults.prometheus_url),
            loki_url=os.environ.get("LOKI_URL", defaults.loki_url),
            tempo_url=os.environ.get("TEMPO_URL", defaults.tempo_url),
            topology_file=os.environ.get("TOPOLOGY_FILE", defaults.topology_file),
            tool_timeout_s=float(os.environ.get("TOOL_TIMEOUT_S", defaults.tool_timeout_s)),
            http_timeout_s=float(os.environ.get("HTTP_TIMEOUT_S", defaults.http_timeout_s)),
            max_result_bytes=int(os.environ.get("MAX_RESULT_BYTES", defaults.max_result_bytes)),
            allowed_hosts=(
                tuple(h.strip() for h in hosts.split(",") if h.strip())
                if hosts
                else defaults.allowed_hosts
            ),
        )
