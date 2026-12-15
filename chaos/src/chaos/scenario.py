"""Scenario files (chaos/scenarios/<id>.yaml): what to break, how to undo it, and the truth.

The schema is strict: an unknown key, category or signal is an error, not a silently
ignored typo. A scenario also can't be loaded unless its ``revert`` list undoes exactly what
its ``inject`` list does, so a fault can't be left behind by a forgotten revert step.
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from chaos.signals import Signal

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")]
# Same rule as scripts/deploy.sh --flag.
FlagName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Service = Literal["order-service", "payment-service", "inventory-service", "notification-service"]


class Category(StrEnum):
    """The spec's fixed list. The agent must answer with one of these."""

    DEPENDENCY_LATENCY = "dependency_latency"
    DEPENDENCY_DOWN = "dependency_down"
    BAD_DEPLOY = "bad_deploy"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    POISON_MESSAGE = "poison_message"
    CONSUMER_STALL = "consumer_stall"
    CONFIG_ERROR = "config_error"
    CASCADING_FAILURE = "cascading_failure"
    EXTERNAL_PROVIDER_DEGRADED = "external_provider_degraded"
    CAPACITY = "capacity"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Actions. Inject actions break something; each has exactly one revert action. ---


class RemoveToxic(_Strict):
    action: Literal["remove_toxic"]
    proxy: Name
    name: Name


class AddToxic(_Strict):
    """A Toxiproxy toxic on one connection: ``latency`` (+ ``jitter``, ms) or ``timeout``."""

    action: Literal["add_toxic"]
    proxy: Name
    name: Name
    type: Literal["latency", "timeout"]
    # downstream = what the dependency sends back to the service.
    stream: Literal["upstream", "downstream"] = "downstream"
    attributes: dict[Literal["latency", "jitter", "timeout"], Annotated[int, Field(ge=0)]]

    def undo(self) -> "RemoveToxic":
        return RemoveToxic(action="remove_toxic", proxy=self.proxy, name=self.name)


class EnableProxy(_Strict):
    action: Literal["enable_proxy"]
    proxy: Name


class DisableProxy(_Strict):
    """Cuts the connection: open connections are closed, new ones are refused."""

    action: Literal["disable_proxy"]
    proxy: Name

    def undo(self) -> "EnableProxy":
        return EnableProxy(action="enable_proxy", proxy=self.proxy)


class ProviderSettings(_Strict):
    """A partial payment-provider-sim config; the bounds match its SimConfig."""

    latency_ms: Annotated[int, Field(ge=0, le=60_000)] | None = None
    latency_jitter_ms: Annotated[int, Field(ge=0, le=60_000)] | None = None
    error_rate: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    decline_rate: Annotated[float, Field(ge=0.0, le=1.0)] | None = None


class RestoreProvider(_Strict):
    """Puts back the provider config that SetProvider saved before changing it."""

    action: Literal["restore_provider"]


class SetProvider(_Strict):
    action: Literal["set_provider"]
    settings: ProviderSettings

    def undo(self) -> "RestoreProvider":
        return RestoreProvider(action="restore_provider")


class UnsetFlags(_Strict):
    action: Literal["unset_flags"]
    service: Service
    # A set, so the order in the YAML file doesn't matter when matching it to SetFlags.
    flags: frozenset[FlagName] = Field(min_length=1)


class SetFlags(_Strict):
    """Runtime feature flags: the service picks them up within a second, no restart, no
    deploy record."""

    action: Literal["set_flags"]
    service: Service
    flags: dict[FlagName, StrictBool | StrictInt] = Field(min_length=1)

    def undo(self) -> "UnsetFlags":
        return UnsetFlags(action="unset_flags", service=self.service, flags=frozenset(self.flags))


class Rollback(_Strict):
    """Deploys the service again without the flags, through scripts/deploy.sh: recorded in the
    deploy log, as a real rollback would be."""

    action: Literal["rollback"]
    service: Service
    flags: frozenset[FlagName] = Field(min_length=1)


class Deploy(_Strict):
    """A deploy through scripts/deploy.sh: rebuilds and restarts the service, and records it
    in the deploy log with its version and changed flags, where the agent can find it.

    Without flags it changes nothing but adds a deploy to the log: noise for a red-herring
    scenario, with nothing to undo.
    """

    action: Literal["deploy"]
    service: Service
    version: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
    flags: dict[FlagName, StrictBool | StrictInt] = Field(default_factory=dict)

    def undo(self) -> "Rollback | None":
        if not self.flags:
            return None
        return Rollback(action="rollback", service=self.service, flags=frozenset(self.flags))


class Restart(_Strict):
    """Restarts the service's container, or starts it if it died. Not a deploy: nothing is
    recorded, as when an operator restarts a process."""

    action: Literal["restart"]
    service: Service


class NeedsRestart(_Strict):
    """Changes nothing itself. Declares that the fault leaves state inside the process that
    removing its flag can't undo (leaked memory), or may kill it (an OOM kill): the revert must
    restart the service, after unsetting the flags."""

    action: Literal["needs_restart"]
    service: Service

    def undo(self) -> "Restart":
        return Restart(action="restart", service=self.service)


InjectAction = Annotated[
    AddToxic | DisableProxy | SetProvider | SetFlags | Deploy | NeedsRestart,
    Field(discriminator="action"),
]
RevertAction = Annotated[
    RemoveToxic | EnableProxy | RestoreProvider | UnsetFlags | Rollback | Restart,
    Field(discriminator="action"),
]
REVERT_ACTIONS: TypeAdapter[list[RevertAction]] = TypeAdapter(list[RevertAction])


class GroundTruth(_Strict):
    """What the agent should conclude. Ids like ``order-service-db`` name a dependency as seen
    from one service."""

    root_cause_service: Name
    category: Category
    expected_signals: list[Signal] = Field(min_length=1)
    # The service a red-herring scenario makes look guilty with a loud but harmless
    # signal. A diagnosis that names it fell for the herring (Phase 6 scores this).
    red_herring: Name | None = None

    @model_validator(mode="after")
    def _no_repeats(self) -> Self:
        if len(set(self.expected_signals)) != len(self.expected_signals):
            raise ValueError("expected_signals lists a signal twice")
        if self.red_herring == self.root_cause_service:
            raise ValueError("red_herring is the root cause itself")
        return self


class Scenario(_Strict):
    id: Name
    description: str = Field(min_length=1)
    inject: list[InjectAction] = Field(min_length=1)
    revert: list[RevertAction] = Field(min_length=1)
    ground_truth: GroundTruth

    @model_validator(mode="after")
    def _revert_undoes_inject(self) -> Self:
        # The same steps in any order. (Actions hold dicts, so they can't go in a set.)
        undos = [u for action in self.inject if (u := action.undo()) is not None]
        same = len(self.revert) == len(undos) and all(u in self.revert for u in undos)
        if not same:
            raise ValueError(f"revert must undo exactly what inject does, in any order: {undos}")
        # Order matters for one thing: a restart before the flags are gone would start the
        # process with the fault still on.
        kinds = [isinstance(step, Restart) for step in self.revert]
        if kinds != sorted(kinds):
            raise ValueError("restart steps must come last in revert")
        return self


class ScenarioError(Exception):
    pass


def load_scenarios(directory: Path) -> dict[str, Scenario]:
    """Every <id>.yaml in the directory, by id; one bad file fails the whole load."""
    scenarios: dict[str, Scenario] = {}
    for path in sorted(directory.glob("*.yaml")):
        try:
            scenario = Scenario.model_validate(yaml.safe_load(path.read_text()))
        except (yaml.YAMLError, ValidationError) as e:
            raise ScenarioError(f"{path.name}: {e}") from e
        if scenario.id != path.stem:
            raise ScenarioError(f"{path.name}: id {scenario.id!r} must match the file name")
        scenarios[scenario.id] = scenario
    return scenarios
