"""The active scenario, on disk (.chaos/state.json), so a fault can be reverted even after the
process that injected it was killed: ``chaos revert`` reads it back.

It holds the revert steps themselves, not just the scenario id, so the revert does what the
injection needs even if the YAML file was edited in between, and whatever an inject step had
to save first (the provider config it replaced).
"""

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chaos.scenario import REVERT_ACTIONS, RevertAction


@dataclass
class ActiveScenario:
    scenario_id: str
    injected_at: str
    revert: list[RevertAction]
    saved: dict[str, Any] = field(default_factory=dict)


class StateFile:
    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> ActiveScenario | None:
        try:
            data = json.loads(self._path.read_text())
        except FileNotFoundError:
            return None
        return ActiveScenario(
            scenario_id=data["scenario_id"],
            injected_at=data["injected_at"],
            revert=REVERT_ACTIONS.validate_python(data["revert"]),
            saved=data["saved"],
        )

    def save(self, active: ActiveScenario) -> None:
        data = {
            "scenario_id": active.scenario_id,
            "injected_at": active.injected_at,
            "revert": REVERT_ACTIONS.dump_python(active.revert, mode="json"),
            "saved": active.saved,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".state.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)
