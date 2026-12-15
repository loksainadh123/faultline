"""Alertmanager's webhook payload (version 4) and the alert text the model reads."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Labels = dict[str, Annotated[str, Field(max_length=2_000)]]


class Alert(BaseModel):
    # Alertmanager may add fields; the agent ignores what it does not use.
    model_config = ConfigDict(extra="ignore", frozen=True)

    status: Literal["firing", "resolved"]
    labels: Annotated[Labels, Field(max_length=50)]
    annotations: Annotated[Labels, Field(max_length=50)] = {}
    starts_at: datetime = Field(alias="startsAt")
    # Alertmanager sends 0001-01-01T00:00:00Z while an alert is firing.
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    # Stable for one alert (its label set): the key for deduplication.
    fingerprint: Annotated[str, Field(min_length=1, max_length=64)]

    @property
    def name(self) -> str:
        return self.labels.get("alertname", "unnamed")

    @property
    def service(self) -> str:
        """Every Faultline rule names the service in `job` (ConsumerLagGrowing copies it
        there from the consumer group)."""
        return self.labels.get("service") or self.labels.get("job") or "unknown"


class AlertmanagerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    version: Literal["4"]
    status: Literal["firing", "resolved"]
    alerts: Annotated[list[Alert], Field(min_length=1, max_length=200)]


def describe(alerts: list[Alert]) -> str:
    """One block per alert, for the model: what fired, where, since when, and why."""
    blocks = []
    for alert in alerts:
        lines = [
            f"alert: {alert.name} ({alert.status})",
            f"service: {alert.service}",
            f"severity: {alert.labels.get('severity', 'unknown')}",
            f"started: {alert.starts_at.isoformat()}",
        ]
        lines += [f"{key}: {value}" for key, value in sorted(alert.annotations.items())]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
