from pathlib import Path
from typing import Any

import pytest
from chaos.scenario import GroundTruth
from incident_agent.diagnosis import parse_diagnosis
from incident_agent.llm.base import Usage
from incident_agent.loop import Investigation, Outcome
from incident_agent.verifier import EvidenceCheck, Verification

from evals.scoring import (
    Result,
    estimated_cost,
    load_prices,
    percentile,
    rate,
    score,
    summarize,
)
from evals.tools import ReplayStats

SERVICES = ["payment-service", "payment-provider-sim", "notification-service"]
TRUTH = GroundTruth.model_validate(
    {
        "root_cause_service": "payment-provider-sim",
        "category": "external_provider_degraded",
        "expected_signals": ["error_rate"],
    }
)
HERRING = TRUTH.model_copy(update={"red_herring": "notification-service"})
PRICES = {"gemini/m": {"input": 1.0, "output": 10.0}}


def diagnosed(
    service: str = "payment-provider-sim",
    category: str = "external_provider_degraded",
    checks: tuple[bool, ...] = (True,),
    **extra: Any,
) -> Investigation:
    submitted = parse_diagnosis(
        {
            "root_cause_service": service,
            "category": category,
            "confidence": 0.8,
            "summary": "s",
            "evidence": [],
            "suggested_action": "a",
            "needs_human": False,
            **extra,
        },
        SERVICES,
    )
    shown = submitted.model_copy(update={"confidence": 0.4, "needs_human": True})
    return Investigation(
        Outcome.DIAGNOSED,
        diagnosis=shown,
        submitted=submitted,
        verification=Verification(
            tuple(EvidenceCheck(f"tc_{i}", ok) for i, ok in enumerate(checks))
        ),
        usage=Usage(1_000, 100),
        duration_s=12.5,
    )


def scored(investigation: Investigation, truth: GroundTruth = TRUTH, **extra: Any) -> Result:
    options: dict[str, Any] = {
        "run_id": "r1",
        "scenario_id": "provider-errors",
        "variant": "V3",
        "repeat": 1,
        "mode": "replay",
        "provider": "gemini",
        "model": "m",
        "prices": PRICES,
    }
    options.update(extra)
    return score(investigation, truth, **options)


def test_a_right_diagnosis() -> None:
    result = scored(
        diagnosed(checks=(True, False)), replay=ReplayStats(exact=3, closest=1, missed=["x"])
    )
    assert result.root_cause_correct and result.service_correct and result.category_correct
    assert result.top2_correct
    assert (result.confidence_submitted, result.confidence_after_check) == (0.8, 0.4)
    assert result.needs_human is True
    assert (result.evidence_items, result.evidence_unverified) == (2, 1)
    assert result.estimated_cost_usd == pytest.approx((1_000 * 1.0 + 100 * 10.0) / 1e6)
    assert (result.replay_exact, result.replay_closest, result.replay_missed) == (3, 1, 1)
    assert result.replay_missed_calls == ["x"]
    assert result.fell_for_herring is None
    assert result.quotes_cut == 0


def test_cut_quotes_are_carried_into_the_result() -> None:
    investigation = diagnosed()
    investigation.quotes_cut = 2
    assert scored(investigation).quotes_cut == 2


def test_the_right_service_with_the_wrong_category_is_not_the_root_cause() -> None:
    result = scored(diagnosed(category="dependency_down"))
    assert result.service_correct and not result.category_correct
    assert not result.root_cause_correct and not result.top2_correct


def test_top2_accepts_the_alternative() -> None:
    result = scored(
        diagnosed(
            service="payment-service",
            alternative={
                "service": "payment-provider-sim",
                "category": "external_provider_degraded",
            },
        )
    )
    assert not result.root_cause_correct and result.top2_correct
    assert result.alternative == "payment-provider-sim/external_provider_degraded"


def test_red_herrings() -> None:
    assert scored(diagnosed(service="notification-service"), HERRING).fell_for_herring is True
    assert scored(diagnosed(), HERRING).fell_for_herring is False
    failed = Investigation(Outcome.FAILED, error="no diagnosis within 300s")
    assert scored(failed, HERRING).fell_for_herring is None


def test_a_failed_run_is_wrong_everywhere_and_has_no_evidence() -> None:
    failed = Investigation(Outcome.FAILED, error="boom", usage=Usage(10, 1))
    result = scored(failed, model="unpriced")
    assert not (result.service_correct or result.root_cause_correct or result.top2_correct)
    assert result.root_cause_service is None and result.error == "boom"
    assert result.evidence_items == 0 and result.estimated_cost_usd is None
    assert result.replay_missed is None


def test_rates_use_the_wilson_interval() -> None:
    half = rate(5, 10)
    assert half.rate == 0.5
    assert half.low == pytest.approx(0.2366, abs=1e-4) and half.high == pytest.approx(
        0.7634, abs=1e-4
    )
    perfect = rate(4, 4)
    assert (
        perfect.rate == 1.0
        and perfect.high == 1.0
        and perfect.low is not None
        and perfect.low < 0.6
    )
    assert rate(0, 0).rate is None


def test_percentile_is_nearest_rank() -> None:
    assert percentile([], 90) is None
    assert percentile([5.0], 90) == 5.0
    assert percentile([float(v) for v in range(1, 11)], 90) == 9.0
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0


def test_summary() -> None:
    results = [
        scored(diagnosed(checks=(True, True))),
        scored(diagnosed(service="payment-service", checks=(False,))),
        scored(Investigation(Outcome.FAILED, error="x", duration_s=30.0)),
    ]
    summary = summarize(results)
    assert (summary.runs, summary.diagnosed) == (3, 2)
    assert (summary.root_cause.k, summary.root_cause.n) == (1, 3)
    assert (summary.hallucinated_evidence.k, summary.hallucinated_evidence.n) == (1, 3)
    assert summary.herring_resistance.n == 0
    assert summary.duration_median_s == 12.5 and summary.duration_p90_s == 30.0
    # The failed run has a priced model but no tokens, so it costs 0, not "unknown".
    assert summary.cost_mean_usd is not None
    assert summary.from_alert_median_s is None and summary.replay_calls == 0


def test_a_cost_is_only_averaged_when_every_run_has_a_price() -> None:
    priced, unpriced = scored(diagnosed()), scored(diagnosed(), model="other")
    assert summarize([priced, unpriced]).cost_mean_usd is None
    assert summarize([]).duration_median_s is None


def test_live_timings_are_summarized() -> None:
    runs = [
        scored(diagnosed(), mode="live").model_copy(
            update={"from_alert_s": a, "from_injection_s": a + 200}
        )
        for a in (60.0, 90.0, 300.0)
    ]
    summary = summarize(runs)
    assert summary.from_alert_median_s == 90.0 and summary.from_alert_p90_s == 300.0
    assert summary.from_injection_median_s == 290.0


def test_prices_file(tmp_path: Path) -> None:
    real = load_prices(Path(__file__).parents[1] / "prices.yaml")
    assert all({"input", "output", "source", "checked"} <= set(p) for p in real.values())
    assert estimated_cost(real, "fake", "scripted", 10, 10) is None
    bad = tmp_path / "prices.yaml"
    bad.write_text("- not a mapping\n")
    with pytest.raises(ValueError, match="mapping"):
        load_prices(bad)
    bad.write_text("")
    assert load_prices(bad) == {}
