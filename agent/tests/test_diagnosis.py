import json
import re
from pathlib import Path
from typing import Any

import pytest

from incident_agent.diagnosis import (
    MAX_QUOTE_CHARS,
    SUBMIT_TOOL,
    Category,
    InvalidDiagnosisError,
    clip_quotes,
    parse_diagnosis,
    submit_tool,
)

SERVICES = ["order-service", "payment-service", "redis"]
CHAOS_SCENARIO = Path(__file__).parents[2] / "chaos" / "src" / "chaos" / "scenario.py"


def valid(**changes: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "root_cause_service": "redis",
        "category": "dependency_down",
        "confidence": 0.8,
        "summary": "Redis is down; payment-service cannot take its locks.",
        "evidence": [
            {"tool_call_id": "tc_0001", "observation": "errors", "quotes": ["Connection refused"]}
        ],
        "suggested_action": "Restart redis.",
        "needs_human": False,
    }
    answer.update(changes)
    return answer


def test_categories_match_the_chaos_scenarios() -> None:
    source = CHAOS_SCENARIO.read_text()
    body = source[source.index("class Category") :].split("\n\n\n")[0]
    assert set(re.findall(r'= "(\w+)"', body)) == {c.value for c in Category}


def test_submit_tool_lists_the_topology_nodes_for_both_service_fields() -> None:
    spec = submit_tool(["redis", "order-service"])
    assert spec.name == SUBMIT_TOOL
    schema = spec.parameters
    assert "$ref" not in json.dumps(schema) and "$defs" not in schema
    assert schema["properties"]["root_cause_service"]["enum"] == ["order-service", "redis"]
    [candidate] = [o for o in schema["properties"]["alternative"]["anyOf"] if "properties" in o]
    assert candidate["properties"]["service"]["enum"] == ["order-service", "redis"]


def test_parses_a_valid_diagnosis() -> None:
    alternative = {"service": "payment-service", "category": "config_error"}
    diagnosis = parse_diagnosis(valid(alternative=alternative), SERVICES)
    assert diagnosis.category is Category.DEPENDENCY_DOWN
    assert diagnosis.alternative is not None
    assert diagnosis.alternative.service == "payment-service"


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"category": "gremlins"}, "category: Input should be"),
        ({"confidence": 2}, "confidence: Input should be less than or equal to 1"),
        ({"evidence": [{"tool_call_id": "tc_1", "observation": "x", "quotes": []}]}, "quotes"),
        ({"extra": 1}, "extra: Extra inputs are not permitted"),
    ],
)
def test_rejects_an_invalid_diagnosis_with_the_reason(
    changes: dict[str, Any], problem: str
) -> None:
    with pytest.raises(InvalidDiagnosisError, match=re.escape(problem)):
        parse_diagnosis(valid(**changes), SERVICES)


def test_a_missing_field_is_named() -> None:
    answer = valid()
    del answer["summary"]
    with pytest.raises(InvalidDiagnosisError, match="summary: Field required"):
        parse_diagnosis(answer, SERVICES)


def test_arguments_that_are_not_an_object_are_rejected() -> None:
    with pytest.raises(InvalidDiagnosisError, match="arguments: Input should be"):
        parse_diagnosis([], SERVICES)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"root_cause_service": "the-database"},
        {"alternative": {"service": "the-database", "category": "capacity"}},
    ],
)
def test_rejects_a_service_that_is_not_in_the_topology(changes: dict[str, Any]) -> None:
    with pytest.raises(InvalidDiagnosisError, match="not a node in the topology: the-database"):
        parse_diagnosis(valid(**changes), SERVICES)


def test_an_alternative_equal_to_the_answer_is_dropped() -> None:
    same = {"service": "redis", "category": "dependency_down"}
    assert parse_diagnosis(valid(alternative=same), SERVICES).alternative is None
    other = {"service": "redis", "category": "capacity"}
    assert parse_diagnosis(valid(alternative=other), SERVICES).alternative is not None


def test_quotes_over_the_limit_are_cut_and_counted() -> None:
    long = "x" * (MAX_QUOTE_CHARS + 50)
    evidence = [
        {"tool_call_id": "tc_1", "observation": "a", "quotes": [long, "short", long]},
        {"tool_call_id": "tc_2", "observation": "b", "quotes": ["fine"]},
    ]
    arguments, cut = clip_quotes(valid(evidence=evidence))
    assert cut == 2
    diagnosis = parse_diagnosis(arguments, SERVICES)
    assert list(diagnosis.evidence[0].quotes) == [
        "x" * MAX_QUOTE_CHARS,
        "short",
        "x" * MAX_QUOTE_CHARS,
    ]
    assert list(diagnosis.evidence[1].quotes) == ["fine"]


@pytest.mark.parametrize(
    "arguments",
    [
        valid(),
        valid(evidence="none"),
        valid(evidence=["not an item", {"quotes": "not a list"}, {"quotes": [7]}]),
        [],
    ],
)
def test_arguments_without_long_quotes_are_returned_as_they_are(arguments: Any) -> None:
    assert clip_quotes(arguments) == (arguments, 0)
