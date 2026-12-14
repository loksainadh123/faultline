"""Writes the services' feature flag files (.chaos/flags/<service>.json).

The services poll their file once a second and keep their last good flags if a read fails
(see their flags modules), so every write replaces the file whole, by rename: a service
never sees half a file. scripts/deploy.sh writes the same files the same way.
"""

import json
import os
import tempfile
from pathlib import Path

FlagValue = bool | int


class FlagFiles:
    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def read(self, service: str) -> dict[str, FlagValue]:
        path = self._dir / f"{service}.json"
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            # Not ours to fix: refusing beats overwriting flags someone else set.
            raise ValueError(f"{path} does not hold a JSON object")
        return data

    def set(self, service: str, flags: dict[str, FlagValue]) -> None:
        self._write(service, self.read(service) | flags)

    def unset(self, service: str, names: frozenset[str]) -> None:
        current = self.read(service)
        self._write(service, {k: v for k, v in current.items() if k not in names})

    def _write(self, service: str, flags: dict[str, FlagValue]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=f".{service}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(flags, f, sort_keys=True)
                f.write("\n")
            # The services run as a non-root user and only need to read it.
            os.chmod(tmp, 0o644)
            os.replace(tmp, self._dir / f"{service}.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
