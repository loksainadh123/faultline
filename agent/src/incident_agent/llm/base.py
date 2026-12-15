"""The provider-neutral conversation: what the agent loop sees of any LLM.

A conversation is a list of messages. The loop appends a `UserText` to start, then
alternates the model's `ModelTurn`s with the `ToolResults` it gets back. Each provider
turns that list into its own wire format.

A model's turn is replayed exactly as the provider returned it (`ModelTurn.raw`), not
rebuilt from the parsed fields. Gemini rejects a function call whose thought signature
is missing, and Claude's thinking blocks must come back unchanged: rebuilding the
turn would drop what the next request needs.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call. `parameters` is a JSON Schema with no `$ref`s."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    # The provider's id for this call, used to pair it with its result. Not the
    # MCP server's tool_call_id, which is in the result and is what evidence cites.
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens
        )

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class StopReason(StrEnum):
    TOOL_CALLS = "tool_calls"
    END = "end"
    MAX_TOKENS = "max_tokens"
    # Blocked by the provider's safety filters, or a malformed function call.
    REFUSED = "refused"
    OTHER = "other"


@dataclass(frozen=True)
class ModelTurn:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    stop: StopReason
    # The provider's own message for this turn, sent back unchanged on later requests.
    raw: Any = field(default=None, repr=False)


@dataclass(frozen=True)
class UserText:
    text: str


@dataclass(frozen=True)
class ToolResults:
    """One user turn answering every call of the previous model turn. `text`, if set,
    follows the results in the same turn (a repair request, the budget notice): the
    providers differ on two user turns in a row, so the loop never sends them."""

    results: list[ToolResult]
    text: str | None = None


Message = UserText | ModelTurn | ToolResults


class LLMError(Exception):
    """The provider could not produce a turn, after any retries. The message is safe to
    store and show: it never contains the API key."""


class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn: ...
