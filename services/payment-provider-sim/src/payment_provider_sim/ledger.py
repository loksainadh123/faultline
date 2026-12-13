"""Idempotency-key bookkeeping, modelled on how real payment APIs (e.g. Stripe) behave.

- The first request with a key is executed and its *final* answer (charged or declined) is stored.
- A repeat with the same key and the same body gets the stored answer again: no second charge.
- A repeat with the same key but a different body is a client bug and is rejected.
- A repeat while the first request is still running is rejected with "in progress".
- Transient errors (503) are not stored, so the client can retry with the same key.
"""

import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class StoredResponse:
    status_code: int
    body: dict[str, Any]


class Lookup(Enum):
    NEW = "new"
    IN_PROGRESS = "in_progress"
    REPLAY = "replay"
    KEY_REUSED = "key_reused"


@dataclass(frozen=True)
class LookupResult:
    outcome: Lookup
    stored: StoredResponse | None = None


def fingerprint(body: dict[str, Any]) -> str:
    """Stable hash of a request body (key order doesn't matter)."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class Ledger:
    """In-memory and bounded: the oldest keys are forgotten first, like a key TTL.

    No locks are needed: the app runs on one asyncio event loop, and begin() contains no
    `await`, so checking and marking a key happen without any other request interleaving.
    """

    def __init__(self, capacity: int = 50_000) -> None:
        self._capacity = capacity
        self._in_progress: dict[str, str] = {}
        self._completed: OrderedDict[str, tuple[str, StoredResponse]] = OrderedDict()
        self.charges_made = 0

    def begin(self, key: str, body_fingerprint: str) -> LookupResult:
        if key in self._completed:
            stored_fingerprint, stored = self._completed[key]
            if stored_fingerprint != body_fingerprint:
                return LookupResult(Lookup.KEY_REUSED)
            return LookupResult(Lookup.REPLAY, stored)
        if key in self._in_progress:
            return LookupResult(Lookup.IN_PROGRESS)
        self._in_progress[key] = body_fingerprint
        return LookupResult(Lookup.NEW)

    def complete(self, key: str, response: StoredResponse) -> None:
        body_fingerprint = self._in_progress.pop(key)
        self._completed[key] = (body_fingerprint, response)
        if len(self._completed) > self._capacity:
            self._completed.popitem(last=False)

    def abandon(self, key: str) -> None:
        """The attempt failed transiently: forget it so a retry starts fresh."""
        self._in_progress.pop(key, None)
