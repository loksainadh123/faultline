"""Settings read from the environment. Defaults target a locally running `make up-obs`."""

import os

from pydantic import BaseModel, ConfigDict, Field

from mcp_observability.embeddings import Provider


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prometheus_url: str = "http://localhost:9090"
    loki_url: str = "http://localhost:3100"
    tempo_url: str = "http://localhost:3200"
    # The deploy log (faultline.deploys), read as mcp_reader: a role that can only
    # SELECT that table (infra/postgres/mcp-reader.sql). No password: the tool says
    # the deploy log isn't configured instead of failing at startup.
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "faultline"
    db_user: str = "mcp_reader"
    db_password: str = Field(default="", repr=False)
    # Runbook search turns text into vectors with this embedder (embeddings.py):
    # "hashing" needs no key (unit tests, CI); "gemini" needs GEMINI_API_KEY.
    embedding_provider: Provider = "hashing"
    gemini_api_key: str = Field(default="", repr=False)
    # Client-side cap on embedding requests; Google doesn't publish the free tier's.
    gemini_requests_per_minute: int = Field(default=30, ge=1, le=3000)
    # Where the indexer (make index-runbooks) reads runbooks/*.md; the server doesn't.
    runbooks_dir: str = "../runbooks"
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
            db_host=os.environ.get("DB_HOST", defaults.db_host),
            db_port=int(os.environ.get("DB_PORT", defaults.db_port)),
            db_name=os.environ.get("DB_NAME", defaults.db_name),
            db_user=os.environ.get("DB_USER", defaults.db_user),
            db_password=os.environ.get("DB_PASSWORD", defaults.db_password),
            embedding_provider=os.environ.get(  # type: ignore[arg-type]  # validated
                "EMBEDDING_PROVIDER", defaults.embedding_provider
            ),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", defaults.gemini_api_key),
            gemini_requests_per_minute=int(
                os.environ.get("GEMINI_REQUESTS_PER_MINUTE", defaults.gemini_requests_per_minute)
            ),
            runbooks_dir=os.environ.get("RUNBOOKS_DIR", defaults.runbooks_dir),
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
