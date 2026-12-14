"""Feature flags from a JSON object file, e.g. {"some_flag": true, "some_limit_ms": 5}.

The fault injector writes the file at runtime and `scripts/deploy.sh --flag` before a
restart; `watch` re-reads it within a second of a change, so a flag can switch a fault on
without a restart.

A missing file means no flags set. A file that can't be parsed keeps the last good values:
broken input must not switch a fault on or off by accident. The log says how many flags are
set, never which: a log line naming the fault would give away the cause that the incident
agent is supposed to find from the symptoms.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

# One version of the file: the injector replaces it, which changes the time or the size.
_Version = tuple[int, int]
_ABSENT: _Version = (-1, -1)


class FeatureFlags:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._values: dict[str, object] = {}
        self._loaded: _Version = _ABSENT
        self.reload()

    def is_on(self, name: str) -> bool:
        """True only when the flag is set to JSON true."""
        return self._values.get(name) is True

    def number(self, name: str, fallback: int) -> int:
        """The flag's whole-number value, or `fallback` when unset or not a whole number."""
        value = self._values.get(name)
        # bool is a subclass of int in Python, so `true` would otherwise read as 1.
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return fallback

    def reload(self) -> None:
        try:
            stat = os.stat(self._path)
            current: _Version = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            current = _ABSENT
        except OSError:
            return  # can't tell whether it changed: keep what we have, try again next time
        if current == self._loaded:
            return
        self._loaded = current  # also when unreadable below, so a broken file is reported once
        if current == _ABSENT:
            self._values = {}
            log.info("feature flags file absent, no flags set")
            return
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError) as e:
            log.warning("feature flags file unreadable, keeping the previous flags: %r", e)
            return
        if not isinstance(data, dict):
            log.warning("feature flags file is not a JSON object, keeping the previous flags")
            return
        self._values = data
        log.info("feature flags reloaded, %d set", len(data))

    async def watch(self, interval_s: float = 1.0) -> None:
        """Re-read the file whenever it changes, until cancelled."""
        # Polling the modification time is simpler and more portable than inotify, which
        # doesn't see changes made outside the Docker VM on every kind of bind mount.
        while True:
            await asyncio.sleep(interval_s)
            self.reload()
