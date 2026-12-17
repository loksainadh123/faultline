"""Replay mode: run agent variants against recorded incidents, with no Docker stack.

The session stops at the first provider error (a spent daily quota, an outage): such a
run says nothing about the agent, so it is not scored, and `--resume` carries on later
from the report file, which is saved after every result.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from incident_agent.alerts import describe
from incident_agent.llm.base import LLMError, LLMProvider, Message, ModelTurn, ToolSpec
from incident_agent.loop import Budget, Investigator

from evals.fixture import Fixture
from evals.report import Report
from evals.runbooks import RunbookSearch
from evals.scoring import Prices, Result, score
from evals.tools import ReplayTools, Restricted
from evals.variants import Variant


class ProviderFailedError(Exception):
    """The model provider failed, so the run measured nothing; the session stops."""


class Watched:
    """Remembers whether the provider raised: the loop turns that into a failed
    investigation, which would wrongly count against the agent."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider
        self.name = provider.name
        self.model = provider.model
        self.error: LLMError | None = None

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        try:
            return await self._provider.complete(system, messages, tools)
        except LLMError as exc:
            self.error = exc
            raise


@dataclass(frozen=True)
class Session:
    services: Sequence[str]
    budget: Budget
    prices: Prices
    # A provider for the next investigation: the same one each time for a real model
    # (one rate limiter for the session), a fresh script for the fake one.
    new_provider: Callable[[], LLMProvider]
    # Answers runbook searches the recording lacks; None leaves them as misses.
    runbooks: RunbookSearch | None = None


async def replay_one(fixture: Fixture, variant: Variant, repeat: int, session: Session) -> Result:
    replay = ReplayTools(fixture, session.runbooks)
    available = [tool.name for tool in fixture.tools]
    provider = Watched(session.new_provider())
    investigator = Investigator(
        provider,
        Restricted(replay, variant.allowed_tools(available)),
        session.services,
        session.budget,
        apply_verification=variant.apply_verification,
        system_prompt=variant.prompt,
    )
    investigation = await investigator.investigate(describe(fixture.alert_models()))
    if provider.error is not None:
        raise ProviderFailedError(str(provider.error))
    if replay.failure is not None:
        raise ProviderFailedError(replay.failure)
    return score(
        investigation,
        fixture.ground_truth,
        run_id=fixture.run_id,
        scenario_id=fixture.scenario_id,
        variant=variant.name,
        repeat=repeat,
        mode="replay",
        provider=provider.name,
        model=provider.model,
        prices=session.prices,
        replay=replay.stats,
    )


async def replay_all(
    fixtures: Sequence[Fixture],
    variants: Sequence[Variant],
    repeats: int,
    session: Session,
    report: Report,
    save: Callable[[Report], None],
    log: Callable[[str], None],
) -> int:
    """Runs every fixture x variant x repeat not already in `report`; returns how many ran."""
    done = {(r.run_id, r.variant, r.repeat) for r in report.results}
    ran = 0
    for fixture in fixtures:
        for variant in variants:
            for repeat in range(1, repeats + 1):
                if (fixture.run_id, variant.name, repeat) in done:
                    continue
                result = await replay_one(fixture, variant, repeat, session)
                report.results.append(result)
                save(report)
                ran += 1
                log(_line(result))
    return ran


def _line(r: Result) -> str:
    verdict = "right" if r.root_cause_correct else "wrong"
    answer = f"{r.root_cause_service}/{r.category}" if r.root_cause_service else r.error
    return (
        f"{r.run_id} {r.variant}#{r.repeat}: {verdict} ({answer}); {r.steps} steps, "
        f"{r.tool_calls} tool calls, {r.input_tokens + r.output_tokens} tokens, "
        f"{r.replay_computed} computed runbook searches, {r.replay_missed} replay misses"
    )


def fixture_names(paths: Sequence[Path], root: Path) -> list[str]:
    return [str(p.relative_to(root)) if p.is_relative_to(root) else str(p) for p in paths]
