"""A recorded incident: what one live run saw, saved so any agent variant can replay it.

A fixture holds the scenario's ground truth, the alerts that fired, the tool schemas
the MCP server offered, and every tool result recorded during the run: the calls the
live agent made and a sweep of standard calls taken at the same moment (Phase 6b), so a
variant that asks a different question still finds an answer. Tool results are stored
as the server returned them, after its redaction.
"""

import gzip
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from chaos.scenario import GroundTruth
from incident_agent.alerts import Alert
from pydantic import BaseModel, ConfigDict, Field

# Bumped when the format changes, so an old fixture is rejected rather than misread.
FIXTURE_VERSION: Literal[1] = 1


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RecordedTool(_Strict):
    name: str
    description: str
    parameters: dict[str, Any]


class RecordedCall(_Strict):
    tool: str
    arguments: dict[str, Any]
    tool_call_id: str
    content: str
    is_error: bool
    # "agent": the live agent made this call; "sweep": a standard call the recorder made.
    source: Literal["agent", "sweep"]


class Fixture(_Strict):
    version: Literal[1] = FIXTURE_VERSION
    # <scenario id>-<UTC time of injection>, unique per live run.
    run_id: str = Field(pattern=r"^[a-z0-9-]+-\d{8}T\d{6}Z$")
    scenario_id: str
    ground_truth: GroundTruth
    injected_at: datetime
    # The alerts as Alertmanager's webhook sends them (the agent's input).
    alerts: list[dict[str, Any]] = Field(min_length=1)
    tools: list[RecordedTool]
    calls: list[RecordedCall]

    def alert_models(self) -> list[Alert]:
        return [Alert.model_validate(alert) for alert in self.alerts]

    @property
    def first_alert_at(self) -> datetime:
        return min(alert.starts_at for alert in self.alert_models())


def save_fixture(fixture: Fixture, path: Path) -> None:
    """Writes JSON, gzipped when the name ends in .gz."""
    data = fixture.model_dump_json(indent=1).encode() + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(data, mtime=0) if path.suffix == ".gz" else data)


def load_fixture(path: Path) -> Fixture:
    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    return Fixture.model_validate(json.loads(data))


def find_fixtures(directory: Path) -> list[Path]:
    """Every fixture under `directory`, in a stable order."""
    return sorted([*directory.rglob("*.json"), *directory.rglob("*.json.gz")])
