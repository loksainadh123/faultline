import functools
import json
import signal
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from chaos.runner import ChaosError, RunRecord
from chaos.scenario import Scenario, load_scenarios
from incident_agent.llm.base import ToolSpec
from incident_agent.llm.fake import FakeProvider
from incident_agent.loop import Budget
from test_report_and_cli import report, result

from evals import cli
from evals.cli import ROOT, main
from evals.fixture import Fixture, load_fixture
from evals.live import Alertmanager, LiveConfig, LiveRecorder, sweep_calls
from evals.replay import ProviderFailedError, Session
from evals.report import load_report, save_report
from evals.tools import ReplayTools
from evals.variants import VARIANTS

from conftest import Broken, cite_breaker_and_submit, make_fixture, recorded

SCENARIO: Scenario = load_scenarios(ROOT / "chaos" / "scenarios")["provider-errors"]
INJECTED = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
SERVICES = ["payment-service", "payment-provider-sim", "notification-service"]


class FakeRunner:
    """Stands in for chaos's Runner: injects (nothing), calls hold, reverts."""

    def __init__(self, problems: list[str] | None = None) -> None:
        self.problems = problems or []
        self.events: list[str] = []

    def run(
        self, scenario: Scenario, rate: int, hold: Callable[[RunRecord], None] | None = None
    ) -> RunRecord:
        record = RunRecord(scenario.id, {}, INJECTED.isoformat(), injected_at=INJECTED.isoformat())
        self.events.append("inject")
        try:
            if hold:
                hold(record)
        finally:
            self.events.append("revert")
        record.problems += self.problems
        return record


class FakeAlertmanager:
    def __init__(self, *answers: list[dict[str, Any]] | Exception) -> None:
        self.answers = list(answers)

    def firing(self) -> list[dict[str, Any]]:
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds

    def monotonic(self) -> float:
        return self.t


def recorder_for(
    tmp_path: Path,
    alertmanager: FakeAlertmanager,
    scripts: list[list[Any]] | None = None,
    runner: FakeRunner | None = None,
    tools: Fixture | None = None,
    provider: Any = None,
) -> tuple[LiveRecorder, Clock, list[str]]:
    clock, lines = Clock(), list[str]()
    queue = [FakeProvider(script) for script in (scripts or [cite_breaker_and_submit()])]
    session = Session(
        SERVICES, Budget(), {}, (lambda: provider) if provider else lambda: queue.pop(0)
    )
    recorder = LiveRecorder(
        runner or FakeRunner(),  # type: ignore[arg-type]
        alertmanager,  # type: ignore[arg-type]
        ReplayTools(tools or make_fixture()),
        session,
        [VARIANTS["V3"]],
        tmp_path,
        LiveConfig(alert_timeout_s=60, settle_s=30, poll_s=5),
        log=lines.append,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: INJECTED + timedelta(minutes=5),
    )
    return recorder, clock, lines


ALERTS = make_fixture().alerts


def test_a_live_run_records_a_fixture_and_scores_the_investigation(tmp_path: Path) -> None:
    am = FakeAlertmanager([], [ALERTS[0]], ALERTS)
    recorder, clock, lines = recorder_for(tmp_path, am)
    live = recorder.run(SCENARIO, rate=2)
    recorder.close()

    assert live.run_id == "provider-errors-20261215T100000Z" and not live.undetected
    # one poll with nothing, then the alert, then the 30 s settle
    assert clock.slept == [5, 30]
    assert live.fixture_path == tmp_path / "provider-errors" / f"{live.run_id}.json"
    fixture = load_fixture(live.fixture_path)
    # the alerts after the settle: both, not only the first one seen
    assert [a["fingerprint"] for a in fixture.alerts] == ["f1", "f2"]
    assert fixture.ground_truth == SCENARIO.ground_truth
    agent = [c for c in fixture.calls if c.source == "agent"]
    sweep = [c for c in fixture.calls if c.source == "sweep"]
    assert [c.tool for c in agent] == ["search_logs"]
    assert {c.tool for c in sweep} >= {"get_service_topology", "search_runbooks"}
    assert [t.name for t in fixture.tools][:2] == ["get_service_topology", "query_metrics"]

    (result,) = live.results
    assert result.mode == "live" and result.root_cause_correct
    # finished 5 minutes after injection; the first alert started at 10:03:00
    assert (result.from_injection_s, result.from_alert_s) == (300.0, 120.0)
    assert any("saved" in line for line in lines)


def test_no_alert_in_time_is_a_detection_miss(tmp_path: Path) -> None:
    recorder, clock, lines = recorder_for(tmp_path, FakeAlertmanager([]))
    live = recorder.run(SCENARIO, rate=2)
    assert live.undetected and live.fixture_path is None and live.results == []
    assert clock.t >= 60
    assert any("detection miss" in line for line in lines)


def test_an_unreachable_alertmanager_is_asked_again(tmp_path: Path) -> None:
    am = FakeAlertmanager(httpx.ConnectError("refused"), ALERTS)
    recorder, _, lines = recorder_for(tmp_path, am)
    assert recorder.run(SCENARIO, rate=2).results
    assert any("could not ask Alertmanager" in line for line in lines)


def test_a_provider_failure_keeps_the_fixture_and_stops_after_the_revert(tmp_path: Path) -> None:
    runner = FakeRunner()
    recorder, _, _ = recorder_for(
        tmp_path, FakeAlertmanager(ALERTS), runner=runner, provider=Broken()
    )
    with pytest.raises(ProviderFailedError, match="quota"):
        recorder.run(SCENARIO, rate=2)
    assert runner.events == ["inject", "revert"]
    (path,) = tmp_path.rglob("*.json")
    assert all(c.source == "sweep" for c in load_fixture(path).calls)


def test_chaos_problems_are_logged(tmp_path: Path) -> None:
    runner = FakeRunner(problems=["no recovery within 600 s"])
    recorder, _, lines = recorder_for(tmp_path, FakeAlertmanager(ALERTS), runner=runner)
    recorder.run(SCENARIO, rate=2)
    assert "chaos checks: no recovery within 600 s" in lines


def test_recordings_are_redacted_before_they_are_written(tmp_path: Path) -> None:
    secret = "password=" + "hunter2hunter2"
    tools = make_fixture(
        calls=[recorded("search_logs", {"container": "payment-service"}, f"login {secret} ok")]
    )
    recorder, _, _ = recorder_for(tmp_path, FakeAlertmanager(ALERTS), tools=tools)
    live = recorder.run(SCENARIO, rate=2)
    assert live.fixture_path is not None
    assert "hunter2" not in live.fixture_path.read_text()


def test_the_sweep_covers_every_value_of_every_enum() -> None:
    def tool(name: str, **properties: Any) -> ToolSpec:
        return ToolSpec(name, name, {"type": "object", "properties": properties})

    planned = sweep_calls(
        [
            tool("get_service_topology"),
            tool(
                "query_metrics",
                template={"enum": ["up", "p99_latency"]},
                service={"enum": ["a", "b", "c"]},
            ),
            tool("get_kafka_lag", consumer_group={"enum": ["a"]}),
            tool(
                "search_logs",
                source={"enum": ["a", "redis"]},
            ),
            tool("find_slow_spans", service={"type": "string"}),
            tool("get_recent_deploys"),
            tool("search_runbooks", query={"type": "string"}),
            tool("get_trace", trace_id={"type": "string"}),
        ]
    )
    names = [name for name, _ in planned]
    assert names.count("query_metrics") == 6
    assert names.count("search_logs") == 6
    assert ("search_logs", {"source": "redis", "level": "warn"}) in planned
    assert names.count("find_slow_spans") == 0  # no enum to sweep over
    assert names.count("search_runbooks") == 10
    assert ("search_runbooks", {"query": "external provider degraded"}) in planned
    assert "get_trace" not in names
    assert sweep_calls([]) == []


def test_alertmanager_answers_in_the_webhook_shape() -> None:
    api: list[dict[str, Any]] = [
        {
            "labels": {"alertname": "B"},
            "annotations": {},
            "startsAt": "2026-12-15T10:05:00Z",
            "endsAt": "2026-12-15T10:20:00Z",
            "fingerprint": "2",
            "status": {"state": "active"},
            "receivers": [{"name": "agent"}],
        },
        {
            "labels": {"alertname": "A"},
            "annotations": {"summary": "s"},
            "startsAt": "2026-12-15T10:04:00Z",
            "endsAt": "2026-12-15T10:19:00Z",
            "fingerprint": "1",
            "status": {"state": "active"},
        },
    ]
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json=api)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        alerts = Alertmanager(http, "http://am:9093/").firing()
    assert [a["fingerprint"] for a in alerts] == ["1", "2"]
    assert alerts[0] == {
        "status": "firing",
        **{k: api[1][k] for k in ("labels", "annotations", "startsAt", "endsAt", "fingerprint")},
    }
    assert seen[0].path == "/api/v2/alerts" and seen[0].params["active"] == "true"


# --- the CLI's live command, with the stack replaced by fakes ---


@pytest.fixture
def fake_stack(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    stack: dict[str, Any] = {"runner": FakeRunner(), "alerts": FakeAlertmanager(ALERTS)}
    monkeypatch.setattr(cli, "live_runner", lambda http, log: stack["runner"])
    monkeypatch.setattr(cli, "Alertmanager", lambda http, url: stack["alerts"])
    monkeypatch.setattr(cli, "McpTools", lambda url, timeout_s: ReplayTools(make_fixture()))
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    # No real waiting: no settle, and "no alert" is decided at the first look.
    no_wait = LiveConfig(alert_timeout_s=0, settle_s=0, poll_s=0)
    monkeypatch.setattr(cli, "LiveRecorder", functools.partial(LiveRecorder, config=no_wait))
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    return stack


def test_cli_live_records_and_reports(tmp_path: Path, fake_stack: dict[str, Any]) -> None:
    args = [
        "live",
        "provider-errors",
        "--fixtures",
        str(tmp_path / "f"),
        "--reports",
        str(tmp_path / "r"),
    ]
    assert main([*args, "--runs", "2"]) == 0
    (path,) = (tmp_path / "r").glob("*-live.json")
    report = load_report(path)
    assert report.mode == "live" and len(report.results) == 2 and len(report.fixtures) == 2
    # The smoke script names payment-service: a wrong answer, scored as one.
    assert not any(r.root_cause_correct for r in report.results)

    fake_stack["alerts"] = FakeAlertmanager([])
    assert main([*args, "--append", str(path)]) == 0
    assert load_report(path).undetected == ["provider-errors-20261215T100000Z"]
    data = json.loads(path.read_text())
    assert len(data["results"]) == 2


@pytest.mark.parametrize(
    ("trouble", "code", "message"),
    [
        (ChaosError("no healthy baseline"), 1, "stopped: no healthy baseline"),
        (KeyboardInterrupt(), 130, "interrupted (the fault was reverted)"),
        (httpx.ConnectError("refused"), 2, "make up-eval"),
    ],
)
def test_cli_live_stops_cleanly(
    tmp_path: Path,
    fake_stack: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    trouble: BaseException,
    code: int,
    message: str,
) -> None:
    class Failing(FakeRunner):
        def run(self, *args: Any, **kwargs: Any) -> RunRecord:
            raise trouble

    fake_stack["runner"] = Failing()
    assert (
        main(["live", "redis-down", "--fixtures", str(tmp_path), "--reports", str(tmp_path)])
        == code
    )
    assert message in capsys.readouterr().err


def test_cli_live_stops_when_the_provider_fails(
    tmp_path: Path,
    fake_stack: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_providers", lambda settings: Broken)
    assert (
        main(
            [
                "live",
                "redis-down",
                "--fixtures",
                str(tmp_path / "f"),
                "--reports",
                str(tmp_path / "r"),
            ]
        )
        == 1
    )
    assert "continue later with --append" in capsys.readouterr().err


def test_cli_live_refuses_bad_input(
    tmp_path: Path, fake_stack: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["live", "no-such-scenario"]) == 2
    assert "no scenario no-such-scenario" in capsys.readouterr().err
    assert main(["live", "--runs", "0"]) == 2
    replay_report = tmp_path / "replay.json"
    save_report(report([result()]), replay_report)
    assert main(["live", "redis-down", "--append", str(replay_report)]) == 2
    assert "is a replay report" in capsys.readouterr().err


def test_sigterm_is_turned_into_an_interrupt() -> None:
    with pytest.raises(KeyboardInterrupt):
        cli._raise_interrupt(signal.SIGTERM, None)
