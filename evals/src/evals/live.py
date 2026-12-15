"""Live mode: break the running stack on purpose, record the incident, investigate it.

One run, inside `chaos run`'s guarantees (a clean baseline first, an automatic revert,
then a full recovery before the next run):

1. inject the scenario and wait for its signals (the chaos runner);
2. wait for Alertmanager to report alerts, then settle 30 s as the agent does, so
   related alerts arrive too; no alert in time is a detection miss, not an agent error;
3. investigate with each live variant through the real MCP tools, recording every call;
4. sweep: record a fixed set of standard tool calls, so replayed variants that ask
   different questions still find answers;
5. save the fixture and score the live investigations.

A provider failure (a spent quota) still saves the fixture, since the recording is
good, then stops the session after the revert.
"""

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from chaos.runner import Runner, RunRecord
from chaos.scenario import Category, Scenario
from incident_agent.alerts import describe
from incident_agent.llm.base import ToolSpec
from incident_agent.loop import Investigation, Investigator
from incident_agent.redaction import redact_text
from incident_agent.tools import ToolBackend

from evals.fixture import Fixture, RecordedCall, save_fixture
from evals.replay import ProviderFailedError, Session, Watched
from evals.scoring import Result, score
from evals.tools import RecordingTools, Restricted
from evals.variants import Variant

# Webhook fields the agent reads; Alertmanager's API returns more.
_ALERT_FIELDS = ("labels", "annotations", "startsAt", "endsAt", "fingerprint")
# search_logs levels the sweep asks for: everything, then the two severe levels.
_LOG_LEVELS: tuple[str | None, ...] = (None, "error", "warn")


@dataclass(frozen=True)
class LiveConfig:
    # Rules wait 2 minutes (`for: 2m`) and Alertmanager groups for 30 s; the
    # error-ratio rules also need a few minutes of a 5-minute rate window to cross.
    alert_timeout_s: float = 480
    # As the agent's worker: let alerts from the same fault arrive before looking.
    settle_s: float = 30
    poll_s: float = 5


class Alertmanager:
    def __init__(self, http: httpx.Client, base: str) -> None:
        self._http = http
        self._base = base.rstrip("/")

    def firing(self) -> list[dict[str, Any]]:
        """Active alerts, in the shape Alertmanager's webhook sends them to the agent."""
        response = self._http.get(
            f"{self._base}/api/v2/alerts",
            params={"active": "true", "silenced": "false", "inhibited": "false"},
        )
        response.raise_for_status()
        alerts = [
            {"status": "firing", **{key: alert[key] for key in _ALERT_FIELDS if key in alert}}
            for alert in response.json()
        ]
        return sorted(alerts, key=lambda a: (a["startsAt"], a["fingerprint"]))


@dataclass
class LiveRun:
    """What one live run produced, for the session to report."""

    run_id: str
    fixture_path: Path | None = None
    results: list[Result] = field(default_factory=list)
    undetected: bool = False
    provider_error: str | None = None


def sweep_calls(tools: Sequence[ToolSpec]) -> list[tuple[str, dict[str, Any]]]:
    """The standard calls, built from the tools' own schemas: every metric template for
    every service, every consumer group's lag, every log source at three levels, slow
    spans per service, all recent deploys, and one runbook search per category (all ten,
    so the sweep doesn't point at the answer)."""
    by_name = {tool.name: tool for tool in tools}
    planned: list[tuple[str, dict[str, Any]]] = []

    def choices(tool: str, argument: str) -> list[Any]:
        spec = by_name[tool].parameters.get("properties", {}).get(argument, {})
        return _enum(spec)

    if "get_service_topology" in by_name:
        planned.append(("get_service_topology", {}))
    if "query_metrics" in by_name:
        planned += [
            ("query_metrics", {"template": t, "service": s})
            for t in choices("query_metrics", "template")
            for s in choices("query_metrics", "service")
        ]
    if "get_kafka_lag" in by_name:
        planned += [
            ("get_kafka_lag", {"consumer_group": g})
            for g in choices("get_kafka_lag", "consumer_group")
        ]
    if "search_logs" in by_name:
        planned += [
            ("search_logs", {"source": s} | ({"level": level} if level else {}))
            for s in choices("search_logs", "source")
            for level in _LOG_LEVELS
        ]
    if "find_slow_spans" in by_name:
        planned += [
            ("find_slow_spans", {"service": s} | ({"errors_only": True} if errors else {}))
            for s in choices("find_slow_spans", "service")
            for errors in (False, True)
        ]
    if "get_recent_deploys" in by_name:
        planned.append(("get_recent_deploys", {}))
    if "search_runbooks" in by_name:
        planned += [("search_runbooks", {"query": str(c).replace("_", " ")}) for c in Category]
    return planned


def _enum(spec: Mapping[str, Any]) -> list[Any]:
    """The allowed values of an argument; none for a free-form one."""
    return list(spec.get("enum", []))


class LiveRecorder:
    """Runs scenarios live. Sync on the outside (the chaos runner blocks and must own
    Ctrl-C so it can revert); the async investigations share one event loop, because the
    provider's HTTP client and rate limiter belong to the loop they were created in."""

    def __init__(
        self,
        runner: Runner,
        alertmanager: Alertmanager,
        tools: ToolBackend,
        session: Session,
        variants: Sequence[Variant],
        fixtures_dir: Path,
        config: LiveConfig = LiveConfig(),
        log: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._runner = runner
        self._alertmanager = alertmanager
        self._tools = tools
        self._session = session
        self._variants = variants
        self._fixtures_dir = fixtures_dir
        self._config = config
        self._log = log
        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now
        self._aio = asyncio.Runner()

    def close(self) -> None:
        self._aio.close()

    def run(self, scenario: Scenario, rate: int) -> LiveRun:
        live = LiveRun(run_id="")

        def hold(record: RunRecord) -> None:
            assert record.injected_at is not None
            injected_at = datetime.fromisoformat(record.injected_at)
            live.run_id = f"{scenario.id}-{injected_at:%Y%m%dT%H%M%SZ}"
            alerts = self._wait_for_alerts()
            if not alerts:
                live.undetected = True
                self._log(f"no alert within {self._config.alert_timeout_s:.0f} s: a detection miss")
                return
            self._log(
                f"alerts: {', '.join(_names(alerts))}; settling {self._config.settle_s:.0f} s"
            )
            self._sleep(self._config.settle_s)
            alerts = self._alertmanager.firing() or alerts
            self._aio.run(self._record(scenario, live, injected_at, alerts))

        chaos = self._runner.run(scenario, rate, hold=hold)
        if chaos.problems:
            self._log(f"chaos checks: {'; '.join(chaos.problems)}")
        if live.provider_error:
            raise ProviderFailedError(live.provider_error)
        return live

    def _wait_for_alerts(self) -> list[dict[str, Any]]:
        deadline = self._monotonic() + self._config.alert_timeout_s
        while True:
            try:
                alerts = self._alertmanager.firing()
            except httpx.HTTPError as exc:
                self._log(f"  could not ask Alertmanager: {exc}")
                alerts = []
            if alerts or self._monotonic() >= deadline:
                return alerts
            self._sleep(self._config.poll_s)

    async def _record(
        self,
        scenario: Scenario,
        live: LiveRun,
        injected_at: datetime,
        alerts: list[dict[str, Any]],
    ) -> None:
        fixture_alerts = Fixture.model_validate(
            {
                "run_id": live.run_id,
                "scenario_id": scenario.id,
                "ground_truth": scenario.ground_truth,
                "injected_at": injected_at,
                "alerts": alerts,
                "tools": [],
                "calls": [],
            }
        )
        first_alert = fixture_alerts.first_alert_at
        text = describe(fixture_alerts.alert_models())
        recorders: list[RecordingTools] = []
        investigations: list[tuple[Variant, Investigation, datetime, str, str]] = []
        for variant in self._variants:
            recorder = RecordingTools(self._tools)
            recorders.append(recorder)
            provider = Watched(self._session.new_provider())
            tool_names = [tool.name for tool in await self._tools.list_tools()]
            investigator = Investigator(
                provider,
                Restricted(recorder, variant.allowed_tools(tool_names)),
                self._session.services,
                self._session.budget,
                apply_verification=variant.apply_verification,
                system_prompt=variant.prompt,
            )
            self._log(f"investigating with {variant.name}")
            investigation = await investigator.investigate(text)
            if provider.error is not None:
                live.provider_error = str(provider.error)
                self._log(f"the model provider failed: {provider.error}")
                break
            investigations.append(
                (variant, investigation, self._now(), provider.name, provider.model)
            )
        self._log("sweeping the standard tool calls")
        sweeper = RecordingTools(self._tools, source="sweep")
        specs = await sweeper.list_tools()
        for name, arguments in sweep_calls(specs):
            await sweeper.call(name, arguments)
        fixture = fixture_alerts.model_copy(
            update={
                "tools": sweeper.tools,
                "calls": [_safe(c) for r in recorders for c in r.calls]
                + [_safe(c) for c in sweeper.calls],
            }
        )
        live.fixture_path = self._fixtures_dir / scenario.id / f"{live.run_id}.json"
        save_fixture(fixture, live.fixture_path)
        self._log(f"saved {live.fixture_path} ({len(fixture.calls)} tool results)")
        for variant, investigation, finished, provider_name, model in investigations:
            result = score(
                investigation,
                scenario.ground_truth,
                run_id=live.run_id,
                scenario_id=scenario.id,
                variant=variant.name,
                repeat=1,
                mode="live",
                provider=provider_name,
                model=model,
                prices=self._session.prices,
            )
            live.results.append(
                result.model_copy(
                    update={
                        "from_alert_s": round((finished - first_alert).total_seconds(), 1),
                        "from_injection_s": round((finished - injected_at).total_seconds(), 1),
                    }
                )
            )


def _safe(call: RecordedCall) -> RecordedCall:
    """The agent's second redaction pass, applied before a recording is written to disk
    (fixtures are committed): what the file holds is no more than what a model saw."""
    return call.model_copy(update={"content": redact_text(call.content)})


def _names(alerts: Sequence[Mapping[str, Any]]) -> list[str]:
    return [f"{a['labels'].get('alertname', '?')}{{{a['labels'].get('job', '')}}}" for a in alerts]
