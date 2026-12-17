from datetime import UTC, datetime
from typing import Any

import pytest
from incident_agent.diagnosis import SUBMIT_TOOL
from incident_agent.llm.base import LLMProvider, Message, ModelTurn
from incident_agent.llm.fake import FakeProvider, calls
from incident_agent.loop import Budget
from incident_agent.tools import ToolServerError

from evals.fixture import Fixture
from evals.replay import ProviderFailedError, Session, replay_all, replay_one
from evals.report import Report
from evals.tools import ReplayTools
from evals.variants import VARIANTS

from conftest import Broken, cite_breaker_and_submit, make_fixture

SERVICES = ["payment-service", "payment-provider-sim", "notification-service"]


def session(*scripts: list[Any]) -> tuple[Session, list[FakeProvider]]:
    providers = [FakeProvider(list(script)) for script in scripts]
    queue = list(providers)
    return (
        Session(SERVICES, Budget(), {}, lambda: queue.pop(0)),
        providers,
    )


def guess(service: str = "payment-service") -> list[Any]:
    return [
        calls(
            (
                SUBMIT_TOOL,
                {
                    "root_cause_service": service,
                    "category": "external_provider_degraded",
                    "confidence": 0.3,
                    "summary": "A guess from the alert.",
                    "evidence": [],
                    "suggested_action": "Look.",
                    "needs_human": True,
                },
            )
        )
    ]


async def test_v3_replays_the_recording_and_its_evidence_verifies(fixture: Fixture) -> None:
    s, (provider,) = session(cite_breaker_and_submit())
    result = await replay_one(fixture, VARIANTS["V3"], 1, s)
    assert result.root_cause_correct and result.mode == "replay"
    assert (result.evidence_items, result.evidence_unverified) == (1, 0)
    assert (result.replay_exact, result.replay_missed) == (1, 0)
    assert {t.name for t in provider.requests[0].tools} == {
        "get_service_topology",
        "query_metrics",
        "search_logs",
        "search_runbooks",
        SUBMIT_TOOL,
    }
    assert provider.requests[0].system == VARIANTS["V3"].prompt
    assert "HighErrorRate" in str(provider.requests[0].messages[0])


async def test_v0_gets_only_the_alert_and_the_submit_tool(fixture: Fixture) -> None:
    s, (provider,) = session(guess())
    result = await replay_one(fixture, VARIANTS["V0"], 1, s)
    assert [t.name for t in provider.requests[0].tools] == [SUBMIT_TOOL]
    assert not result.root_cause_correct and result.evidence_items == 0
    assert result.tool_calls == 0 and result.replay_exact == 0


async def test_v1_cannot_search_the_runbooks(fixture: Fixture) -> None:
    s, (provider,) = session(cite_breaker_and_submit())
    await replay_one(fixture, VARIANTS["V1"], 1, s)
    assert "search_runbooks" not in {t.name for t in provider.requests[0].tools}


async def test_a_quote_that_is_not_in_the_result_counts_as_hallucinated(fixture: Fixture) -> None:
    script = cite_breaker_and_submit()
    original = script[1]

    def invent(messages: list[Message]) -> ModelTurn:
        turn: ModelTurn = original(messages)
        args = dict(turn.tool_calls[0].arguments)
        args["evidence"] = [dict(args["evidence"][0], quotes=["timeout after 30s"])]
        return calls((SUBMIT_TOOL, args))

    s, _ = session([script[0], invent])
    v2 = await replay_one(fixture, VARIANTS["V2"], 1, s)
    assert v2.evidence_unverified == 1
    # V2 does not act on it: the confidence is what the model said.
    assert v2.confidence_after_check == v2.confidence_submitted == 0.9


async def test_a_provider_failure_stops_the_session_without_scoring(fixture: Fixture) -> None:
    broken: LLMProvider = Broken()
    s = Session(SERVICES, Budget(), {}, lambda: broken)
    with pytest.raises(ProviderFailedError, match="quota"):
        await replay_one(fixture, VARIANTS["V3"], 1, s)


async def test_a_failed_runbook_embedding_stops_the_session_without_scoring(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(self: ReplayTools, name: str, arguments: Any) -> Any:
        self.failure = "could not embed a runbook question: quota"
        raise ToolServerError(self.failure)

    monkeypatch.setattr(ReplayTools, "call", fail)
    s, _ = session(cite_breaker_and_submit())
    with pytest.raises(ProviderFailedError, match="could not embed"):
        await replay_one(fixture, VARIANTS["V3"], 1, s)


async def test_replay_all_skips_what_the_report_already_has() -> None:
    fixtures = [make_fixture(), make_fixture(run_id="redis-down-20261215T110000Z")]
    report = Report(
        created_at=datetime(2026, 12, 15, tzinfo=UTC),
        git_commit="abc",
        mode="replay",
        provider="fake",
        model="scripted",
        variants=["V0"],
        fixtures=[],
        results=[],
    )
    s, _ = session(guess(), guess(), guess())
    saved: list[int] = []
    lines: list[str] = []
    first = await replay_all(
        fixtures[:1],
        [VARIANTS["V0"]],
        2,
        s,
        report,
        lambda r: saved.append(len(r.results)),
        lines.append,
    )
    assert first == 2 and saved == [1, 2]
    again = await replay_all(
        fixtures,
        [VARIANTS["V0"]],
        1,
        s,
        report,
        lambda r: saved.append(len(r.results)),
        lines.append,
    )
    assert again == 1 and len(report.results) == 3
    assert "wrong (payment-service/external_provider_degraded)" in lines[0]
