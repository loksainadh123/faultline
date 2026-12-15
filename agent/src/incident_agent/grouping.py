"""Which incident a firing alert belongs to.

One fault fires several alerts: Redis down raises payment-service's error rate, then
order-service's consumer lag. Investigating each alert separately would spend the
model's budget three times on one cause, and could give three different answers. So:

* an alert already in an open incident (same Alertmanager fingerprint) is a repeat;
* otherwise it joins the open incident that last took an alert, if that was within
  the window and the incident has a service equal or next to the alert's service in
  the topology (a dependency edge or a shared Kafka topic);
* otherwise it opens a new incident.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from incident_agent.topology import Topology


@dataclass(frozen=True)
class OpenIncident:
    id: UUID
    services: frozenset[str]
    fingerprints: frozenset[str]
    last_alert_at: datetime


@dataclass(frozen=True)
class Repeat:
    incident_id: UUID


@dataclass(frozen=True)
class Join:
    incident_id: UUID


@dataclass(frozen=True)
class New:
    pass


Placement = Repeat | Join | New


def place(
    service: str,
    fingerprint: str,
    open_incidents: Sequence[OpenIncident],
    topology: Topology,
    *,
    now: datetime,
    window: timedelta,
) -> Placement:
    for incident in open_incidents:
        if fingerprint in incident.fingerprints:
            return Repeat(incident.id)
    candidates = [
        incident
        for incident in open_incidents
        if now - incident.last_alert_at <= window
        and any(topology.related(member, service) for member in incident.services)
    ]
    if candidates:
        return Join(max(candidates, key=lambda incident: incident.last_alert_at).id)
    return New()
