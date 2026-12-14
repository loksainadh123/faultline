"""Settings read from the environment. Defaults target a locally running `make up-core`."""

import os

from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "notifications"
    db_user: str = "notifications_svc"
    db_password: str = ""
    # Postgres allows 60 connections in total, shared by every service.
    db_pool_max: int = Field(default=5, ge=1, le=20)
    kafka_bootstrap_servers: str = "localhost:19092"
    kafka_group_id: str = "notification-service"
    # Spans go to the OpenTelemetry Collector only when the obs profile runs.
    traces_export_enabled: bool = False
    otlp_traces_endpoint: str = "http://localhost:4318/v1/traces"
    # Written by the fault injector and scripts/deploy.sh; Compose mounts its directory
    # read-only. No file, no flags.
    flags_file: str = "/etc/faultline/flags/notification-service.json"

    @classmethod
    def from_env(cls) -> "Settings":
        defaults = cls()
        return cls(
            db_host=os.environ.get("DB_HOST", defaults.db_host),
            db_port=int(os.environ.get("DB_PORT", defaults.db_port)),
            db_name=os.environ.get("DB_NAME", defaults.db_name),
            db_user=os.environ.get("DB_USER", defaults.db_user),
            db_password=os.environ.get("DB_PASSWORD", defaults.db_password),
            db_pool_max=int(os.environ.get("DB_POOL_MAX", defaults.db_pool_max)),
            kafka_bootstrap_servers=os.environ.get(
                "KAFKA_BOOTSTRAP_SERVERS", defaults.kafka_bootstrap_servers
            ),
            kafka_group_id=os.environ.get("KAFKA_GROUP_ID", defaults.kafka_group_id),
            traces_export_enabled=os.environ.get("TRACES_EXPORT_ENABLED", "false").lower()
            == "true",
            otlp_traces_endpoint=os.environ.get(
                "OTLP_TRACES_ENDPOINT", defaults.otlp_traces_endpoint
            ),
            flags_file=os.environ.get("FLAGS_FILE", defaults.flags_file),
        )
