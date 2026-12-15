"""One scenario, start to finish: healthy baseline, inject, wait for the expected signals,
revert (always), wait for recovery.

The revert runs whatever happens after the first change, including Ctrl-C and errors, and
the active scenario is on disk before anything changes, so ``chaos revert`` can finish the
job if this process dies.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from chaos.scenario import InjectAction, RevertAction, Scenario
from chaos.signals import Signal
from chaos.state import ActiveScenario, StateFile


class Probe(Protocol):
    """What the runner reads from the stack."""

    def not_ready(self) -> list[str]: ...
    def has_traffic(self) -> bool: ...
    def signals(self, signals: list[Signal]) -> dict[Signal, dict[str, float]]: ...
    def alerts(self) -> list[str]: ...


class Injector(Protocol):
    def inject(
        self, action: InjectAction, active: ActiveScenario, persist: Callable[[], None]
    ) -> None: ...
    def revert(self, action: RevertAction, active: ActiveScenario) -> None: ...


class Load(Protocol):
    def start(self, rate: int) -> None: ...
    def stop(self) -> None: ...


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...
    def now(self) -> datetime: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> datetime:
        return datetime.now(UTC)


@dataclass(frozen=True)
class Timeouts:
    # Rate windows are 1 minute, so a fresh load needs about that long to show, and a service
    # that sat idle can be slow for its first minute of traffic.
    baseline_s: float = 300
    # Clean for a whole rate window before injecting: otherwise warm-up noise that a window
    # has not caught yet ends up looking like part of the fault.
    baseline_hold_s: float = 60
    signals_s: float = 300
    # Alert rules look back 5 minutes; their pending and firing alerts must clear too.
    recovery_s: float = 600
    poll_s: float = 5


@dataclass
class RunRecord:
    scenario_id: str
    ground_truth: dict[str, Any]
    started_at: str
    injected_at: str | None = None
    reverted_at: str | None = None
    finished_at: str | None = None
    # Per signal: seconds after injection it was first seen, and its peak per service.
    signals: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems


class ChaosError(Exception):
    pass


class Runner:
    def __init__(
        self,
        probe: Probe,
        injector: Injector,
        load: Load,
        state: StateFile,
        clock: Clock,
        log: Callable[[str], None],
        timeouts: Timeouts = Timeouts(),
    ) -> None:
        self._probe = probe
        self._injector = injector
        self._load = load
        self._state = state
        self._clock = clock
        self._log = log
        self._timeouts = timeouts

    # --- inject and revert on their own (chaos inject / chaos revert) ---

    def inject(self, scenario: Scenario) -> None:
        if (active := self._state.load()) is not None:
            raise ChaosError(f"{active.scenario_id} is still active: run `chaos revert` first")
        active = ActiveScenario(
            scenario_id=scenario.id,
            injected_at=self._clock.now().isoformat(),
            revert=list(scenario.revert),
        )
        # On disk before the first change: from here on, `chaos revert` can undo it.
        self._state.save(active)
        for action in scenario.inject:
            self._log(f"inject: {action.action} {_describe(action)}")
            self._injector.inject(action, active, lambda: self._state.save(active))

    def revert(self) -> list[str]:
        """Runs every revert step, even after one fails. Returns the failures; the state file
        is kept unless there were none, so the revert can be retried."""
        active = self._state.load()
        if active is None:
            return []
        errors = []
        for action in active.revert:
            self._log(f"revert: {action.action} {_describe(action)}")
            try:
                self._injector.revert(action, active)
            except Exception as e:  # noqa: BLE001 - every step must get its chance
                errors.append(f"{action.action}: {e}")
        if not errors:
            self._state.clear()
        return errors

    # --- a full run (chaos run) ---

    def run(
        self, scenario: Scenario, rate: int, hold: Callable[[RunRecord], None] | None = None
    ) -> RunRecord:
        """Baseline, inject, wait for the signals, revert, recover. `hold` runs while the
        fault is still in, after its signals showed (the eval harness investigates there);
        the revert happens whatever it does."""
        if (active := self._state.load()) is not None:
            raise ChaosError(f"{active.scenario_id} is still active: run `chaos revert` first")
        if down := self._probe.not_ready():
            raise ChaosError(f"not ready: {', '.join(down)} (start the stack with make up-chaos)")
        expected = scenario.ground_truth.expected_signals
        record = RunRecord(
            scenario_id=scenario.id,
            ground_truth=scenario.ground_truth.model_dump(mode="json"),
            started_at=self._clock.now().isoformat(),
        )
        self._log(f"starting load: {rate} orders/s")
        self._load.start(rate)
        try:
            self._wait_until(
                "a healthy baseline with traffic",
                self._baseline_problems,
                self._timeouts.baseline_s,
                hold_s=self._timeouts.baseline_hold_s,
            )
            record.injected_at = self._clock.now().isoformat()
            try:
                self.inject(scenario)
                self._watch_signals(expected, record)
                if hold is not None:
                    hold(record)
            finally:
                errors = self.revert()
                record.reverted_at = self._clock.now().isoformat()
            if errors:
                raise ChaosError(f"revert failed ({'; '.join(errors)}): run `chaos revert`")
            try:
                self._wait_until("recovery", self._recovery_problems, self._timeouts.recovery_s)
            except ChaosError as e:
                record.problems.append(str(e))
        finally:
            self._log("stopping load")
            self._load.stop()
        record.finished_at = self._clock.now().isoformat()
        return record

    # Both check every signal, not only the scenario's: anything present before the fault
    # would be mistaken for one of its symptoms, and anything left after it would be blamed
    # on the next scenario.
    def _baseline_problems(self) -> list[str]:
        problems = [f"{s} not ready" for s in self._probe.not_ready()]
        if not self._probe.has_traffic():
            problems.append("no orders arriving yet")
        problems += [f"{s} already present" for s in self._probe.signals(list(Signal))]
        problems += [f"alert {a}" for a in self._probe.alerts()]
        return problems

    def _recovery_problems(self) -> list[str]:
        problems = [f"{s} not ready" for s in self._probe.not_ready()]
        problems += [f"{s} still present" for s in self._probe.signals(list(Signal))]
        problems += [f"alert {a}" for a in self._probe.alerts()]
        return problems

    def _watch_signals(self, expected: list[Signal], record: RunRecord) -> None:
        start = self._clock.monotonic()
        self._log(f"waiting for {', '.join(expected)}")
        while True:
            elapsed = self._clock.monotonic() - start
            try:
                present = self._probe.signals(expected)
            except Exception as e:  # noqa: BLE001 - see _wait_until
                self._log(f"  could not check signals: {e}")
                present = {}
            for signal, by_service in present.items():
                seen = record.signals.setdefault(
                    signal, {"first_seen_after_s": round(elapsed), "peak": {}}
                )
                if not seen["peak"]:
                    self._log(f"  {signal} after {elapsed:.0f} s: {_values(by_service)}")
                for service, value in by_service.items():
                    seen["peak"][service] = max(value, seen["peak"].get(service, value))
            missing = [s for s in expected if s not in record.signals]
            if not missing:
                return
            if elapsed >= self._timeouts.signals_s:
                record.problems.append(
                    f"not seen within {self._timeouts.signals_s:.0f} s: {', '.join(missing)}"
                )
                return
            self._clock.sleep(self._timeouts.poll_s)

    def _wait_until(
        self, what: str, problems: Callable[[], list[str]], timeout_s: float, hold_s: float = 0
    ) -> None:
        """Until ``problems`` is empty, and has stayed empty for ``hold_s``."""
        start = self._clock.monotonic()
        self._log(f"waiting for {what}")
        last: list[str] = []
        clean_since: float | None = None
        while True:
            now = self._clock.monotonic()
            try:
                current = problems()
            except Exception as e:  # noqa: BLE001
                # One failed query (Prometheus busy, the laptop just woke up) is a reason to
                # look again, not to abandon a run whose fault is already in.
                current = [f"could not check: {e}"]
            if current:
                clean_since = None
                if current != last:
                    self._log(f"  waiting on: {'; '.join(current)}")
            else:
                clean_since = now if clean_since is None else clean_since
                if now - clean_since >= hold_s:
                    self._log(f"  {what} after {now - start:.0f} s")
                    return
            last = current
            if now - start >= timeout_s:
                reason = "; ".join(current) or f"not clean for {hold_s:.0f} s in a row"
                raise ChaosError(f"no {what} within {timeout_s:.0f} s: {reason}")
            self._clock.sleep(self._timeouts.poll_s)


def _describe(action: InjectAction | RevertAction) -> str:
    return " ".join(
        f"{k}={v}" for k, v in action.model_dump(exclude={"action"}, exclude_none=True).items()
    )


def _values(by_service: dict[str, float]) -> str:
    return ", ".join(f"{service} {value:.3g}" for service, value in sorted(by_service.items()))
