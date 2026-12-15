from collections.abc import Sequence
from typing import Any

import pytest
from chaos.scenario import GroundTruth
from incident_agent.diagnosis import SUBMIT_TOOL
from incident_agent.llm.base import LLMError, Message, ModelTurn, ToolResults, ToolSpec
from incident_agent.llm.fake import calls

from evals.fixture import Fixture, RecordedCall, RecordedTool

ERROR_RATIO = '{"template": "http_error_ratio", "service": "payment-service", "value": 0.0874}'
BREAKER = '{"lines": ["CircuitBreaker \'provider\' is OPEN and does not permit further calls"]}'

TOOLS = [
    RecordedTool(
        name="get_service_topology", description="topology", parameters={"type": "object"}
    ),
    RecordedTool(
        name="query_metrics",
        description="metrics",
        parameters={
            "type": "object",
            "properties": {
                "template": {"type": "string"},
                "service": {"type": "string"},
                "minutes": {"type": "integer", "default": 15},
            },
        },
    ),
    RecordedTool(
        name="search_logs",
        description="logs",
        parameters={"type": "object", "properties": {"container": {"type": "string"}}},
    ),
    RecordedTool(
        name="search_runbooks",
        description="runbooks",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
    ),
]


def recorded(tool: str, arguments: dict[str, Any], content: str, **extra: Any) -> RecordedCall:
    return RecordedCall(
        tool=tool,
        arguments=arguments,
        tool_call_id=extra.get("tool_call_id", "tc_00000000000000aa"),
        content=content,
        is_error=extra.get("is_error", False),
        source=extra.get("source", "agent"),
    )


def make_fixture(**changes: Any) -> Fixture:
    data: dict[str, Any] = {
        "run_id": "provider-errors-20261215T100000Z",
        "scenario_id": "provider-errors",
        "ground_truth": GroundTruth.model_validate(
            {
                "root_cause_service": "payment-provider-sim",
                "category": "external_provider_degraded",
                "expected_signals": ["error_rate"],
            }
        ),
        "injected_at": "2026-12-15T10:00:00Z",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "HighErrorRate", "job": "payment-service"},
                "annotations": {"summary": "payment-service: 8.7% of Kafka messages fail"},
                "startsAt": "2026-12-15T10:03:30Z",
                "endsAt": "0001-01-01T00:00:00Z",
                "fingerprint": "f1",
            },
            {
                "status": "firing",
                "labels": {"alertname": "ConsumerLagGrowing", "job": "payment-service"},
                "annotations": {},
                "startsAt": "2026-12-15T10:03:00Z",
                "endsAt": "0001-01-01T00:00:00Z",
                "fingerprint": "f2",
            },
        ],
        "tools": TOOLS,
        "calls": [
            recorded("get_service_topology", {}, '{"nodes": ["payment-service"]}'),
            recorded(
                "query_metrics",
                {"template": "http_error_ratio", "service": "payment-service", "minutes": 15},
                ERROR_RATIO,
            ),
            recorded(
                "query_metrics",
                {"template": "http_error_ratio", "service": "payment-service", "minutes": 60},
                '{"value": 0.03}',
                source="sweep",
            ),
            recorded("search_logs", {"container": "payment-service"}, BREAKER),
        ],
    }
    data.update(changes)
    return Fixture.model_validate(data)


@pytest.fixture
def fixture() -> Fixture:
    return make_fixture()


def cite_breaker_and_submit(service: str = "payment-provider-sim") -> list[Any]:
    """A script: read the logs, then submit `service` quoting the breaker line."""

    def submit(messages: Sequence[Message]) -> ModelTurn:
        last = next(m for m in reversed(messages) if isinstance(m, ToolResults))
        tool_call_id = last.results[0].content.split("\n")[0].removeprefix("tool_call_id: ")
        return calls(
            (
                SUBMIT_TOOL,
                {
                    "root_cause_service": service,
                    "category": "external_provider_degraded",
                    "confidence": 0.9,
                    "summary": "The provider's breaker is open.",
                    "evidence": [
                        {
                            "tool_call_id": tool_call_id,
                            "observation": "The breaker is open.",
                            "quotes": ["is OPEN"],
                        }
                    ],
                    "suggested_action": "Wait for the provider.",
                    "needs_human": False,
                },
            )
        )

    return [calls(("search_logs", {"container": "payment-service"})), submit]


class Broken:
    """A provider whose every request fails, like one whose daily quota is spent."""

    name, model = "gemini", "m"

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        raise LLMError("429: quota exhausted")
