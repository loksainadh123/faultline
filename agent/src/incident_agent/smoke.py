"""The script the `fake` provider plays when the agent runs as a service (CI's smoke
test): it exercises the whole path (alert, tool call over MCP, submission, evidence
check, storage) without calling a model or needing an API key."""

import re
from collections.abc import Sequence

from incident_agent.diagnosis import SUBMIT_TOOL
from incident_agent.llm.base import Message, ModelTurn, ToolResults
from incident_agent.llm.fake import Step, calls

_CITED = re.compile(r"^tool_call_id: (tc_\w+)$", re.MULTILINE)


def smoke_script() -> list[Step]:
    return [calls(("get_service_topology", {})), _submit]


def _submit(messages: Sequence[Message]) -> ModelTurn:
    results = next(m for m in reversed(messages) if isinstance(m, ToolResults))
    ids = [match.group(1) for r in results.results if (match := _CITED.search(r.content))]
    evidence = [
        {
            "tool_call_id": tool_call_id,
            "observation": "The topology lists payment-service.",
            "quotes": ["payment-service"],
        }
        for tool_call_id in ids
    ]
    return calls(
        (
            SUBMIT_TOOL,
            {
                "root_cause_service": "payment-service",
                "category": "dependency_down",
                "confidence": 0.0,
                "summary": "Smoke test: scripted answer, no model was called.",
                "evidence": evidence,
                "suggested_action": "None: this is a smoke test.",
                "needs_human": True,
            },
        )
    )
