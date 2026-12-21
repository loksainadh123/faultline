"""Settings read from the environment. Defaults target a locally running `make up-agent`."""

import os

from pydantic import BaseModel, ConfigDict, Field

from incident_agent.llm import ProviderName
from incident_agent.loop import Budget


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    llm_provider: ProviderName = "gemini"
    # Empty: the provider's default model.
    llm_model: str = ""
    gemini_api_key: str = Field(default="", repr=False)
    anthropic_api_key: str = Field(default="", repr=False)
    ollama_url: str = "http://host.docker.internal:11434"
    # Client-side limit, below the free tier's (which Google does not publish per model).
    llm_requests_per_minute: int = Field(default=10, ge=1, le=1_000)
    llm_timeout_s: float = Field(default=60.0, gt=0, le=300)
    llm_max_output_tokens: int = Field(default=4_096, ge=256, le=32_000)

    mcp_url: str = "http://localhost:8087/mcp"
    # Above the tool server's own 10 s limit, so its timeout message arrives first.
    tool_timeout_s: float = Field(default=20.0, gt=0, le=120)

    max_steps: int = Field(default=10, ge=1, le=50)
    max_tokens: int = Field(default=150_000, ge=1_000, le=2_000_000)
    wall_clock_s: float = Field(default=240.0, gt=0, le=1_800)
    # Off only to measure the model without the evidence check (eval variants).
    apply_verification: bool = True

    # Wait after an incident opens before investigating, so related alerts can join.
    settle_s: float = Field(default=30.0, ge=0, le=600)
    group_window_s: float = Field(default=900.0, gt=0, le=86_400)
    topology_file: str = "../topology.yaml"

    # The services' feature flag files, mounted read-only; empty: propose no flag changes.
    flags_dir: str = ""
    # How long a remediation proposal waits for a decision before it expires.
    action_ttl_s: float = Field(default=1_800.0, ge=60, le=86_400)
    expire_every_s: float = Field(default=30.0, gt=0, le=600)
    # Host header values the API answers to (comma-separated): refusing others stops a
    # web page from reaching the API through DNS rebinding.
    allowed_hosts: str = "localhost,127.0.0.1,agent"

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "agent"
    db_user: str = "agent_svc"
    db_password: str = Field(default="", repr=False)
    # Postgres allows 60 connections in total, shared by every service.
    db_pool_max: int = Field(default=3, ge=1, le=10)

    def budget(self) -> Budget:
        return Budget(
            max_steps=self.max_steps, max_tokens=self.max_tokens, wall_clock_s=self.wall_clock_s
        )

    def allowed_host_list(self) -> list[str]:
        return [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]

    @classmethod
    def from_env(cls) -> "Settings":
        env = {
            field: os.environ[field.upper()]
            for field in cls.model_fields
            if field.upper() in os.environ
        }
        # Pydantic converts the strings ("12", "true") to each field's type, and rejects
        # a value it cannot convert, so a typo in the environment stops the service.
        return cls.model_validate(env)
