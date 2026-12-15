from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chaos.runner import ChaosError, Runner, RunRecord, Timeouts
from chaos.scenario import InjectAction, RevertAction, Scenario
from chaos.signals import Signal
from chaos.state import ActiveScenario, StateFile

SCENARIO = Scenario.model_validate(
    {
        "id": "redis-down",
        "description": "Redis is gone",
        "inject": [{"action": "disable_proxy", "proxy": "redis"}],
        "revert": [{"action": "enable_proxy", "proxy": "redis"}],
        "ground_truth": {
            "root_cause_service": "redis",
            "category": "dependency_down",
            "expected_signals": ["error_rate", "consumer_lag"],
        },
    }
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds

    def now(self) -> datetime:
        return datetime(2026, 12, 14, tzinfo=UTC)


class World:
    """The stack, the injector and the load generator in one fake. Signals appear a while
    after the fault and disappear a while after the revert."""

    def __init__(self, clock: FakeClock, events: list[str]) -> None:
        self.clock = clock
        self.events = events
        self.fault_since: float | None = None
        self.reverted_at: float | None = None
        self.symptom_delay = {Signal.ERROR_RATE: 20.0, Signal.CONSUMER_LAG: 60.0}
        self.recovery_delay = 30.0
        self.traffic = True
        self.down: list[str] = []
        self.fail_revert = False
        self.fail_inject = False
        # Warm-up latency on a service the fault has nothing to do with.
        self.noise_until = 0.0

    # Probe
    def not_ready(self) -> list[str]:
        return self.down

    def has_traffic(self) -> bool:
        return self.traffic

    def signals(self, signals: list[Signal]) -> dict[Signal, dict[str, float]]:
        present: dict[Signal, dict[str, float]] = {}
        if Signal.P99_LATENCY in signals and self.clock.t < self.noise_until:
            present[Signal.P99_LATENCY] = {"order-service": 1.75}
        for s in signals:
            if self.fault_since is None:
                continue
            started = self.clock.t - self.fault_since >= self.symptom_delay.get(s, 1e9)
            ended = (
                self.reverted_at is not None
                and self.clock.t - self.reverted_at >= self.recovery_delay
            )
            if started and not ended:
                present[s] = {"payment-service": 1.0}
        return present

    def alerts(self) -> list[str]:
        return []

    # Injector
    def inject(
        self, action: InjectAction, active: ActiveScenario, persist: Callable[[], None]
    ) -> None:
        if self.fail_inject:
            raise RuntimeError("toxiproxy down")
        self.events.append(f"inject {action.action}")
        self.fault_since = self.clock.t

    def revert(self, action: RevertAction, active: ActiveScenario) -> None:
        if self.fail_revert:
            raise RuntimeError("toxiproxy down")
        self.events.append(f"revert {action.action}")
        self.reverted_at = self.clock.t

    # Load
    def start(self, rate: int) -> None:
        self.events.append(f"load start {rate}")

    def stop(self) -> None:
        self.events.append("load stop")


Setup = tuple[Runner, World, StateFile, list[str]]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    clock, events = FakeClock(), list[str]()
    world = World(clock, events)
    state = StateFile(tmp_path / "state.json")
    runner = Runner(world, world, world, state, clock, log=lambda line: None, timeouts=Timeouts())
    return runner, world, state, events


def test_a_run_injects_sees_the_signals_reverts_and_recovers(setup: Setup) -> None:
    runner, world, state, events = setup
    record = runner.run(SCENARIO, rate=2)

    assert record.passed, record.problems
    assert events == ["load start 2", "inject disable_proxy", "revert enable_proxy", "load stop"]
    assert record.signals["error_rate"]["first_seen_after_s"] == 20
    assert record.signals["consumer_lag"]["first_seen_after_s"] == 60
    assert record.signals["consumer_lag"]["peak"] == {"payment-service": 1.0}
    assert state.load() is None


def test_injects_only_after_every_signal_was_absent_for_a_whole_window(setup: Setup) -> None:
    runner, world, _, events = setup
    world.noise_until = 40
    record = runner.run(SCENARIO, rate=2)
    assert record.passed, record.problems
    assert world.fault_since is not None and world.fault_since >= 40 + 60


def test_noise_that_never_settles_means_no_injection(setup: Setup) -> None:
    runner, world, state, events = setup
    world.noise_until = 10_000
    expected = "^no healthy baseline with traffic within 300 s: p99_latency already present"
    with pytest.raises(ChaosError, match=expected):
        runner.run(SCENARIO, rate=2)
    assert events == ["load start 2", "load stop"]


def test_a_failed_check_is_retried_not_fatal(setup: Setup) -> None:
    runner, world, state, _ = setup
    real = world.signals
    failures = iter([True, False, False, True] + [False] * 1000)

    def flaky(signals: list[Signal]) -> dict[Signal, dict[str, float]]:
        if next(failures):
            raise RuntimeError("Prometheus timed out")
        return real(signals)

    world.signals = flaky  # type: ignore[method-assign]
    record = runner.run(SCENARIO, rate=2)
    assert record.passed, record.problems
    assert state.load() is None


def test_signals_that_never_appear_fail_the_run_but_it_still_reverts(setup: Setup) -> None:
    runner, world, state, events = setup
    del world.symptom_delay[Signal.CONSUMER_LAG]

    record = runner.run(SCENARIO, rate=2)

    assert not record.passed
    assert record.problems == ["not seen within 300 s: consumer_lag"]
    assert "revert enable_proxy" in events
    assert state.load() is None


def test_no_recovery_fails_the_run(setup: Setup) -> None:
    runner, world, _, events = setup
    world.recovery_delay = 10_000
    record = runner.run(SCENARIO, rate=2)
    assert record.problems == [
        "no recovery within 600 s: error_rate still present; consumer_lag still present"
    ]
    assert events[-1] == "load stop"


def test_ctrl_c_while_waiting_for_signals_reverts_and_stops_the_load(setup: Setup) -> None:
    runner, world, state, events = setup

    def interrupted(signals: list[Signal]) -> dict[Signal, dict[str, float]]:
        if world.fault_since is not None:
            raise KeyboardInterrupt
        return {}

    world.signals = interrupted  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        runner.run(SCENARIO, rate=2)
    assert events == ["load start 2", "inject disable_proxy", "revert enable_proxy", "load stop"]
    assert state.load() is None


def test_hold_runs_while_the_fault_is_in_after_its_signals(setup: Setup) -> None:
    runner, world, _, events = setup

    def hold(record: RunRecord) -> None:
        assert "consumer_lag" in record.signals
        events.append("hold")

    assert runner.run(SCENARIO, rate=2, hold=hold).passed
    assert events == [
        "load start 2",
        "inject disable_proxy",
        "hold",
        "revert enable_proxy",
        "load stop",
    ]


def test_a_failing_hold_still_reverts(setup: Setup) -> None:
    runner, _, state, events = setup

    def hold(record: RunRecord) -> None:
        raise RuntimeError("the model provider is down")

    with pytest.raises(RuntimeError, match="provider"):
        runner.run(SCENARIO, rate=2, hold=hold)
    assert events[-2:] == ["revert enable_proxy", "load stop"]
    assert state.load() is None


def test_a_failed_inject_is_reverted(setup: Setup) -> None:
    runner, world, state, events = setup
    world.fail_inject = True
    with pytest.raises(RuntimeError, match="toxiproxy down"):
        runner.run(SCENARIO, rate=2)
    assert events == ["load start 2", "revert enable_proxy", "load stop"]
    assert state.load() is None


def test_a_failed_revert_keeps_the_state_for_chaos_revert(setup: Setup) -> None:
    runner, world, state, events = setup
    world.fail_revert = True
    with pytest.raises(ChaosError, match="revert failed"):
        runner.run(SCENARIO, rate=2)
    active = state.load()
    assert active is not None and active.scenario_id == "redis-down"
    assert events[-1] == "load stop"

    world.fail_revert = False
    assert runner.revert() == []
    assert state.load() is None


def test_a_run_refuses_to_start_while_a_scenario_is_active(setup: Setup) -> None:
    runner, _, _, events = setup
    runner.inject(SCENARIO)
    with pytest.raises(ChaosError, match="redis-down is still active"):
        runner.run(SCENARIO, rate=2)
    with pytest.raises(ChaosError, match="still active"):
        runner.inject(SCENARIO)
    assert events == ["inject disable_proxy"]


def test_a_run_refuses_to_start_on_an_unready_stack(setup: Setup) -> None:
    runner, world, _, events = setup
    world.down = ["redis"]
    with pytest.raises(ChaosError, match="not ready: redis"):
        runner.run(SCENARIO, rate=2)
    assert events == []


def test_no_traffic_means_no_injection(setup: Setup) -> None:
    runner, world, state, events = setup
    world.traffic = False
    with pytest.raises(ChaosError, match="no orders arriving yet"):
        runner.run(SCENARIO, rate=2)
    assert events == ["load start 2", "load stop"]
    assert state.load() is None


def test_revert_with_nothing_active_does_nothing(setup: Setup) -> None:
    runner, _, _, events = setup
    assert runner.revert() == []
    assert events == []
