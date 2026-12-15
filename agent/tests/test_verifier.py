import json

import pytest

from incident_agent.diagnosis import Category, Diagnosis, Evidence
from incident_agent.verifier import Verification, apply_verification, verify

METRICS = json.dumps(
    {
        "tool_call_id": "tc_metrics",
        "series": [{"service": "payment-service", "values": [[1765000000, 0.4612]]}],
    }
)
LOGS = json.dumps(
    {
        "tool_call_id": "tc_logs",
        "lines": [{"message": 'redis said "Connection refused"\tafter 523ms'}],
    }
)
OUTPUTS = {
    "tc_metrics": METRICS,
    "tc_logs": LOGS,
    "tc_text": "plain text, not JSON: 17 errors",
    "tc_odd": '{"ratio": NaN, "limit": Infinity, "count": 3}',
}


def diagnosis(*evidence: tuple[str, list[str]], confidence: float = 0.8) -> Diagnosis:
    return Diagnosis(
        root_cause_service="redis",
        category=Category.DEPENDENCY_DOWN,
        confidence=confidence,
        summary="Redis is down.",
        evidence=[Evidence(tool_call_id=i, observation="seen", quotes=q) for i, q in evidence],
        suggested_action="Restart redis.",
        needs_human=False,
    )


@pytest.mark.parametrize(
    ("tool_call_id", "quote"),
    [
        ("tc_metrics", "payment-service"),
        ("tc_metrics", "PAYMENT-SERVICE"),
        ("tc_metrics", "0.4612"),
        ("tc_metrics", "0.46"),  # rounded
        ("tc_metrics", "0.461"),  # cut short
        ("tc_metrics", "1765000000"),
        ("tc_logs", 'redis said "Connection refused" after'),  # unescaped, whitespace folded
        ("tc_logs", "523"),  # a number inside a log text
        ("tc_text", "not  JSON"),
        ("tc_text", "17"),
        ("tc_odd", "3"),
    ],
)
def test_a_quote_found_in_the_cited_output_is_verified(tool_call_id: str, quote: str) -> None:
    result = verify(diagnosis((tool_call_id, [quote])), OUTPUTS)
    assert result.checks[0].verified, result.checks[0].problem
    assert result.unverified == 0
    assert result.verified_fraction == 1.0


@pytest.mark.parametrize(
    ("tool_call_id", "quote"),
    [
        ("tc_metrics", "0.47"),  # neither the rounding nor the cut of 0.4612
        ("tc_metrics", "0.6"),
        ("tc_metrics", "order-service"),
        ("tc_logs", "0.4612"),  # true, but in another call's output
        ("tc_metrics", "ab"),  # too short to mean anything
        ("tc_metrics", "0." + "1" * 40),  # more digits than can be compared
    ],
)
def test_a_quote_missing_from_the_cited_output_is_not_verified(
    tool_call_id: str, quote: str
) -> None:
    result = verify(diagnosis((tool_call_id, [quote])), OUTPUTS)
    assert not result.checks[0].verified
    assert result.checks[0].problem == f"not found in that result: {quote!r}"


def test_an_unknown_tool_call_id_is_not_verified() -> None:
    result = verify(diagnosis(("tc_invented", ["payment-service"])), OUTPUTS)
    assert result.checks[0].problem == "no such tool_call_id"


def test_every_quote_of_an_item_must_be_found() -> None:
    result = verify(diagnosis(("tc_metrics", ["payment-service", "0.9"])), OUTPUTS)
    assert result.checks[0].problem == "not found in that result: '0.9'"


def test_confidence_scales_with_the_verified_share() -> None:
    answer = diagnosis(("tc_metrics", ["0.46"]), ("tc_invented", ["x" * 5]), confidence=0.8)
    result = verify(answer, OUTPUTS)
    assert result.verified_fraction == 0.5
    checked = apply_verification(answer, result)
    assert checked.confidence == 0.4
    assert checked.needs_human


def test_fully_verified_evidence_leaves_the_diagnosis_alone() -> None:
    answer = diagnosis(("tc_metrics", ["0.46"]))
    assert apply_verification(answer, verify(answer, OUTPUTS)) == answer


def test_a_diagnosis_without_evidence_needs_a_human() -> None:
    answer = diagnosis()
    result = verify(answer, OUTPUTS)
    assert result == Verification(())
    assert result.verified_fraction == 0.0
    checked = apply_verification(answer, result)
    assert checked.confidence == 0.0
    assert checked.needs_human
