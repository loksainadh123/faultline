"""Turns a diagnosis into remediation proposals that a human approves or rejects (ADR 0017).

Code picks the action, not the model: the model's diagnosis schema and prompt stay as
Phase 6 measured them, and what can ever be proposed is a short fixed list. The executor
runs ``check`` again on every approved action before it touches anything.
"""

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from incident_agent.diagnosis import Category, Diagnosis

log = logging.getLogger("incident_agent.remediation")

# The shop's own services: the only containers an action may touch. Databases, Redis,
# Redpanda and the payment provider are left to a human with the runbook.
APP_SERVICES = frozenset(
    {"order-service", "payment-service", "inventory-service", "notification-service"}
)
# The rule scripts/deploy.sh applies to flag names.
FLAG_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_FLAGS = 16


class Kind(StrEnum):
    UNSET_FLAGS = "unset_flags"
    RESTART_SERVICE = "restart_service"


class NotAllowedError(ValueError):
    """The action is not one the executor may run."""


@dataclass(frozen=True)
class Proposal:
    kind: Kind
    service: str
    reason: str
    # unset_flags: each flag with the value it had when proposed.
    flags: Mapping[str, Any] = field(default_factory=dict)


def check(kind: str, service: str, flags: Sequence[str]) -> Kind:
    """Returns the action's kind, or raises NotAllowedError. Shared by proposing and running."""
    try:
        action = Kind(kind)
    except ValueError:
        raise NotAllowedError(f"unknown action kind {kind!r}") from None
    if service not in APP_SERVICES:
        raise NotAllowedError(f"{service!r} is not a service actions may touch")
    if action is Kind.RESTART_SERVICE:
        if flags:
            raise NotAllowedError("restart_service takes no flags")
        return action
    if not flags or len(flags) > MAX_FLAGS:
        raise NotAllowedError(f"unset_flags needs 1 to {MAX_FLAGS} flags")
    if len(set(flags)) != len(flags):
        raise NotAllowedError("a flag is listed twice")
    bad = [name for name in flags if not FLAG_NAME.fullmatch(name)]
    if bad:
        raise NotAllowedError(f"not a flag name: {bad[0]!r}")
    return action


def propose(diagnosis: Diagnosis, flags_on: Mapping[str, Any]) -> list[Proposal]:
    """At most two proposals for the diagnosed service, in the order they should run.

    ``flags_on`` is the service's flags file as it is now. Almost every fault in the
    catalog is a flag change, and turning flags off undoes it without a redeploy.
    """
    service = diagnosis.root_cause_service
    if service not in APP_SERVICES:
        return []
    proposals = []
    # A name the executor would refuse is left out rather than proposed.
    names = [name for name in sorted(flags_on) if FLAG_NAME.fullmatch(name)][:MAX_FLAGS]
    flags = {name: flags_on[name] for name in names}
    if flags:
        shown = ", ".join(f"{name}={json.dumps(value)}" for name, value in flags.items())
        proposals.append(
            Proposal(
                Kind.UNSET_FLAGS,
                service,
                f"Turn off the feature flags set on {service} ({shown}), "
                "so it goes back to its default behaviour.",
                flags,
            )
        )
    if diagnosis.category is Category.RESOURCE_EXHAUSTION:
        proposals.append(
            Proposal(
                Kind.RESTART_SERVICE,
                service,
                f"Restart {service}: the diagnosis is resource exhaustion, and only a "
                "restart gives back what the process already holds.",
            )
        )
    return proposals


class FlagFileError(ValueError):
    pass


def read_flags(directory: Path, service: str) -> dict[str, Any]:
    """A service's flags file (.chaos/flags/<service>.json, mounted read-only); a missing
    file means no flags are set."""
    # The service name comes from the model: never build a path from anything else.
    if service not in APP_SERVICES:
        raise FlagFileError(f"no flags file for {service!r}")
    path = directory / f"{service}.json"
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise FlagFileError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict):
        raise FlagFileError(f"{path} does not hold a JSON object")
    return data


def proposer(flags_dir: Path | None) -> Callable[[Diagnosis], list[Proposal]]:
    """What the worker calls after a diagnosis. Without a flags directory (tests, or the
    agent outside Compose) only restarts can be proposed."""

    def build(diagnosis: Diagnosis) -> list[Proposal]:
        flags: dict[str, Any] = {}
        if flags_dir is not None and diagnosis.root_cause_service in APP_SERVICES:
            try:
                flags = read_flags(flags_dir, diagnosis.root_cause_service)
            except FlagFileError as e:
                # Proposing nothing for the flags is safe; the human still has the runbook.
                log.warning("flags not read", extra={"error": str(e)})
        return propose(diagnosis, flags)

    return build
