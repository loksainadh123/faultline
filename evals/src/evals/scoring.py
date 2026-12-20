"""Scores one investigation against the ground truth, and summarizes many.

Choices that change the numbers, stated once here:
* A run that ends without a diagnosis (failed, timed out) counts as wrong in every
  accuracy. Leaving it out would reward a variant for giving up.
* Accuracy is judged on the diagnosis the model submitted, before verification lowers
  its confidence: verification changes how much to trust an answer, not the answer.
* "Root cause" is right when both the service and the category are. Top-2 is right when
  the primary or the alternative candidate gets both.
* The hallucinated-evidence rate is unverified evidence items over all evidence items,
  for every variant, whether or not its verification was applied.
* Red-herring resistance counts runs of a red-herring scenario that ended with a
  diagnosis, and asks whether that diagnosis avoided the herring's service.
* Rates come with a 95% Wilson interval, because the samples are small.
"""

import math
import statistics
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml
from chaos.scenario import GroundTruth
from incident_agent.loop import Investigation, Outcome
from pydantic import BaseModel, ConfigDict

from evals.tools import ReplayStats


class Result(BaseModel):
    """One investigation of one recorded incident by one variant."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    scenario_id: str
    variant: str
    repeat: int
    mode: str
    provider: str
    model: str
    outcome: str
    error: str | None
    root_cause_service: str | None
    category: str | None
    alternative: str | None
    confidence_submitted: float | None
    confidence_after_check: float | None
    needs_human: bool | None
    truth_service: str
    truth_category: str
    red_herring: str | None
    service_correct: bool
    category_correct: bool
    root_cause_correct: bool
    top2_correct: bool
    fell_for_herring: bool | None
    evidence_items: int
    evidence_unverified: int
    steps: int
    tool_calls: int
    repairs: int
    budget_exhausted: str | None
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: float | None
    duration_s: float
    replay_exact: int | None = None
    replay_closest: int | None = None
    # Runbook searches answered from the index snapshot; None in reports made before it.
    replay_computed: int | None = None
    replay_missed: int | None = None
    # Each missed call as "<tool> <arguments as JSON>", to see what a recording lacks.
    replay_missed_calls: list[str] = []
    # Evidence quotes cut to the schema's length (ADR 0016); None in reports made before.
    quotes_cut: int | None = None
    # Live runs only: seconds from injection, and from the first alert, to the diagnosis.
    from_injection_s: float | None = None
    from_alert_s: float | None = None


Prices = dict[str, dict[str, Any]]


def load_prices(path: Path) -> Prices:
    loaded = yaml.safe_load(path.read_text()) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{path}: expected a mapping of provider/model to prices")
    return loaded


def estimated_cost(
    prices: Prices, provider: str, model: str, tokens_in: int, tokens_out: int
) -> float | None:
    price = prices.get(f"{provider}/{model}")
    if price is None:
        return None
    return (tokens_in * float(price["input"]) + tokens_out * float(price["output"])) / 1_000_000


def score(
    investigation: Investigation,
    truth: GroundTruth,
    *,
    run_id: str,
    scenario_id: str,
    variant: str,
    repeat: int,
    mode: str,
    provider: str,
    model: str,
    prices: Prices,
    replay: ReplayStats | None = None,
) -> Result:
    submitted = investigation.submitted if investigation.outcome is Outcome.DIAGNOSED else None
    shown = investigation.diagnosis if submitted is not None else None
    service = submitted.root_cause_service if submitted else None
    category = str(submitted.category) if submitted else None
    alternative = submitted.alternative if submitted else None
    right_service = service == truth.root_cause_service
    right_category = category == str(truth.category)
    right_alternative = (
        alternative is not None
        and alternative.service == truth.root_cause_service
        and str(alternative.category) == str(truth.category)
    )
    checks = investigation.verification.checks if submitted and investigation.verification else ()
    usage = investigation.usage
    return Result(
        run_id=run_id,
        scenario_id=scenario_id,
        variant=variant,
        repeat=repeat,
        mode=mode,
        provider=provider,
        model=model,
        outcome=str(investigation.outcome),
        error=investigation.error,
        root_cause_service=service,
        category=category,
        alternative=f"{alternative.service}/{alternative.category}" if alternative else None,
        confidence_submitted=submitted.confidence if submitted else None,
        confidence_after_check=shown.confidence if shown else None,
        needs_human=shown.needs_human if shown else None,
        truth_service=truth.root_cause_service,
        truth_category=str(truth.category),
        red_herring=truth.red_herring,
        service_correct=right_service,
        category_correct=right_category,
        root_cause_correct=right_service and right_category,
        top2_correct=(right_service and right_category) or right_alternative,
        fell_for_herring=(
            None if truth.red_herring is None or service is None else service == truth.red_herring
        ),
        evidence_items=len(checks),
        evidence_unverified=sum(1 for check in checks if not check.verified),
        steps=len(investigation.steps),
        tool_calls=len(investigation.tool_calls),
        repairs=investigation.repairs,
        budget_exhausted=investigation.budget_exhausted,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        estimated_cost_usd=estimated_cost(
            prices, provider, model, usage.input_tokens, usage.output_tokens
        ),
        duration_s=investigation.duration_s,
        replay_exact=replay.exact if replay else None,
        replay_closest=replay.closest if replay else None,
        replay_computed=replay.computed if replay else None,
        replay_missed=len(replay.missed) if replay else None,
        replay_missed_calls=list(replay.missed) if replay else [],
        quotes_cut=investigation.quotes_cut,
    )


class Rate(BaseModel):
    k: int
    n: int
    # None when n is 0: there is nothing to report.
    rate: float | None
    low: float | None
    high: float | None


def rate(k: int, n: int, z: float = 1.96) -> Rate:
    """k of n, with the Wilson score interval (sound for small n and for 0 or n)."""
    if n == 0:
        return Rate(k=0, n=0, rate=None, low=None, high=None)
    p = k / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return Rate(k=k, n=n, rate=p, low=max(0.0, centre - margin), high=min(1.0, centre + margin))


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile: always one of the measured values, never interpolated."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


class Summary(BaseModel):
    runs: int
    diagnosed: int
    root_cause: Rate
    service: Rate
    category: Rate
    top2: Rate
    hallucinated_evidence: Rate
    herring_resistance: Rate
    duration_median_s: float | None
    duration_p90_s: float | None
    tool_calls_mean: float | None
    tokens_mean: float | None
    cost_mean_usd: float | None
    replay_calls: int
    replay_missed: int
    # None when no replayed run counted computed answers (reports made before ADR 0015).
    replay_computed: int | None
    from_alert_median_s: float | None
    from_alert_p90_s: float | None
    from_injection_median_s: float | None
    from_injection_p90_s: float | None


def summarize(results: Iterable[Result]) -> Summary:
    runs = list(results)
    diagnosed = [r for r in runs if r.outcome == str(Outcome.DIAGNOSED)]
    herring_runs = [r for r in diagnosed if r.fell_for_herring is not None]
    costs = [r.estimated_cost_usd for r in runs if r.estimated_cost_usd is not None]
    replayed = [r for r in runs if r.replay_missed is not None]

    def count(test: Callable[[Result], bool]) -> Rate:
        return rate(sum(1 for r in runs if test(r)), len(runs))

    def timing(values: list[float | None]) -> tuple[float | None, float | None]:
        measured = [v for v in values if v is not None]
        return (statistics.median(measured) if measured else None, percentile(measured, 90))

    from_alert = timing([r.from_alert_s for r in runs])
    from_injection = timing([r.from_injection_s for r in runs])
    return Summary(
        runs=len(runs),
        diagnosed=len(diagnosed),
        root_cause=count(lambda r: r.root_cause_correct),
        service=count(lambda r: r.service_correct),
        category=count(lambda r: r.category_correct),
        top2=count(lambda r: r.top2_correct),
        hallucinated_evidence=rate(
            sum(r.evidence_unverified for r in runs), sum(r.evidence_items for r in runs)
        ),
        herring_resistance=rate(
            sum(1 for r in herring_runs if not r.fell_for_herring), len(herring_runs)
        ),
        duration_median_s=statistics.median([r.duration_s for r in runs]) if runs else None,
        duration_p90_s=percentile([r.duration_s for r in runs], 90),
        tool_calls_mean=statistics.fmean([r.tool_calls for r in runs]) if runs else None,
        tokens_mean=(
            statistics.fmean([r.input_tokens + r.output_tokens for r in runs]) if runs else None
        ),
        # Only when every run's model has a known price: a partial mean would mislead.
        cost_mean_usd=statistics.fmean(costs) if runs and len(costs) == len(runs) else None,
        replay_calls=sum(
            (r.replay_exact or 0)
            + (r.replay_closest or 0)
            + (r.replay_computed or 0)
            + (r.replay_missed or 0)
            for r in replayed
        ),
        replay_missed=sum(r.replay_missed or 0 for r in replayed),
        replay_computed=(
            sum(r.replay_computed or 0 for r in replayed)
            if any(r.replay_computed is not None for r in replayed)
            else None
        ),
        from_alert_median_s=from_alert[0],
        from_alert_p90_s=from_alert[1],
        from_injection_median_s=from_injection[0],
        from_injection_p90_s=from_injection[1],
    )
