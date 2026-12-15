"""A provider that plays back a script: for tests and CI, where no model is called.

Each step is either a fixed `ModelTurn` or a function of the conversation so far, so a
step can cite a tool_call_id that only exists once an earlier tool call has run.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from incident_agent.llm.base import (
    LLMError,
    Message,
    ModelTurn,
    StopReason,
    ToolCall,
    ToolSpec,
    Usage,
)

# Token counts for scripted turns: small, fixed, so budgets can be tested.
FAKE_USAGE = Usage(100, 20)

Step = ModelTurn | Callable[[Sequence[Message]], ModelTurn]


@dataclass(frozen=True)
class Request:
    system: str
    messages: list[Message]
    tools: list[ToolSpec]


@dataclass
class FakeProvider:
    script: list[Step]
    name: str = "fake"
    model: str = "scripted"
    # Every request the agent made, for tests to inspect.
    requests: list[Request] = field(default_factory=list)

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        self.requests.append(Request(system, list(messages), list(tools)))
        if not self.script:
            raise LLMError("the fake provider's script is exhausted")
        step = self.script.pop(0)
        return step(messages) if callable(step) else step


def calls(*calls: tuple[str, dict[str, Any]], usage: Usage = FAKE_USAGE) -> ModelTurn:
    """A turn that calls these tools, in order."""
    tool_calls = [ToolCall(f"fake-{i}", name, args) for i, (name, args) in enumerate(calls)]
    return ModelTurn("", tool_calls, usage, StopReason.TOOL_CALLS)


def text(answer: str, *, usage: Usage = FAKE_USAGE) -> ModelTurn:
    """A turn that answers in text and calls nothing."""
    return ModelTurn(answer, [], usage, StopReason.END)
