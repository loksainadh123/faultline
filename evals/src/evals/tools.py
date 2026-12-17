"""Tool backends for evaluation: restrict a variant's tools, record a live run, replay one.

All three implement the agent's `ToolBackend`, so the investigation loop runs unchanged
whether its tools are live, recorded or replayed.
"""

import json
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from incident_agent.llm.base import ToolSpec
from incident_agent.tools import ToolBackend, ToolOutcome, ToolServerError

from evals.fixture import Fixture, RecordedCall, RecordedTool
from evals.runbooks import EmbeddingFailedError, RunbookSearch
from evals.variants import RUNBOOK_TOOL

# Arguments that only widen or narrow what a query returns. A replayed call that differs
# from a recorded one only in these is answered with the closest recording.
WINDOW_ARGUMENTS = frozenset({"minutes", "hours", "limit"})


class Restricted:
    """Offers only the tools a variant is allowed; a call to any other is refused."""

    def __init__(self, backend: ToolBackend, allowed: Collection[str] | None) -> None:
        self._backend = backend
        # None: every tool the backend has.
        self._allowed = None if allowed is None else frozenset(allowed)

    async def list_tools(self) -> list[ToolSpec]:
        tools = await self._backend.list_tools()
        return [t for t in tools if self._allowed is None or t.name in self._allowed]

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if self._allowed is not None and name not in self._allowed:
            return ToolOutcome("", f"unknown tool: {name}", is_error=True)
        return await self._backend.call(name, arguments)


class RecordingTools:
    """Passes every request through to the live backend and keeps a copy of the answer."""

    def __init__(self, backend: ToolBackend, source: Literal["agent", "sweep"] = "agent") -> None:
        self._backend = backend
        self._source = source
        self.tools: list[RecordedTool] = []
        self.calls: list[RecordedCall] = []

    async def list_tools(self) -> list[ToolSpec]:
        tools = await self._backend.list_tools()
        self.tools = [
            RecordedTool(name=t.name, description=t.description, parameters=t.parameters)
            for t in tools
        ]
        return tools

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        outcome = await self._backend.call(name, arguments)
        # A call that never reached a tool has no answer worth replaying.
        if outcome.tool_call_id:
            self.calls.append(
                RecordedCall(
                    tool=name,
                    arguments=dict(arguments),
                    tool_call_id=outcome.tool_call_id,
                    content=outcome.content,
                    is_error=outcome.is_error,
                    source=self._source,
                )
            )
        return outcome


@dataclass
class ReplayStats:
    exact: int = 0
    # Answered by a recording that differs only in window arguments.
    closest: int = 0
    # Runbook searches answered by ranking the index snapshot (evals.runbooks).
    computed: int = 0
    missed: list[str] = field(default_factory=list)

    @property
    def calls(self) -> int:
        return self.exact + self.closest + self.computed + len(self.missed)


class ReplayTools:
    """Answers tool calls from a fixture instead of the live stack.

    Matching, in order: the same tool with the same arguments (after filling in each
    schema default the caller left out); else, for a runbook search, the answer worked
    out from the index snapshot, which needs no live state (ADR 0015); else the same tool
    and the same arguments apart from `WINDOW_ARGUMENTS`, taking the recording whose
    windows are closest; else an error result saying the call is not in the recording.
    Every outcome gets a fresh tool_call_id, as a live call would, and `stats` counts how
    each call was answered, so a report can show how faithful the replay was.
    """

    def __init__(self, fixture: Fixture, runbooks: RunbookSearch | None = None) -> None:
        self._tools = {tool.name: tool for tool in fixture.tools}
        self._exact: dict[str, RecordedCall] = {}
        self._loose: dict[str, list[RecordedCall]] = defaultdict(list)
        for call in fixture.calls:
            arguments = self._with_defaults(call.tool, call.arguments)
            # The first recording of a call wins: it is what the live agent saw.
            self._exact.setdefault(_key(call.tool, arguments), call)
            self._loose[_key(call.tool, _without_windows(arguments))].append(call)
        self._runbooks = runbooks
        self._issued = 0
        self.stats = ReplayStats()
        # Set when a runbook question could not be embedded; the run must not be scored.
        self.failure: str | None = None

    async def list_tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(tool.name, tool.description, tool.parameters) for tool in self._tools.values()
        ]

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if name not in self._tools:
            return ToolOutcome("", f"unknown tool: {name}", is_error=True)
        wanted = self._with_defaults(name, arguments)
        recorded = self._exact.get(_key(name, wanted))
        if recorded is not None:
            self.stats.exact += 1
            return self._answer(recorded.content, recorded.is_error)
        if name == RUNBOOK_TOOL and self._runbooks is not None:
            try:
                content = await self._runbooks.answer(wanted, self._next_id())
            except EmbeddingFailedError as exc:
                self.failure = f"could not embed a runbook question: {exc}"
                # Ends the investigation; replay_one then stops the session unscored.
                raise ToolServerError(self.failure) from exc
            if content is not None:
                self.stats.computed += 1
                return self._answer(content, is_error=False)
        candidates = self._loose.get(_key(name, _without_windows(wanted)), [])
        if candidates:
            self.stats.closest += 1
            best = min(
                candidates, key=lambda c: _distance(self._with_defaults(name, c.arguments), wanted)
            )
            return self._answer(best.content, best.is_error)
        self.stats.missed.append(_key(name, wanted))
        return self._answer(
            f"Error executing tool {name}: this call is not in the recording of this incident "
            "(replay mode). Try other arguments or another tool.",
            is_error=True,
        )

    def _answer(self, content: str, is_error: bool) -> ToolOutcome:
        tool_call_id = self._next_id()
        self._issued += 1
        return ToolOutcome(tool_call_id, content, is_error)

    def _next_id(self) -> str:
        """The id the next answer gets; a computed result carries it inside, as a live one does."""
        return f"tc_{self._issued + 1:016x}"

    def _with_defaults(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        tool = self._tools.get(name)
        properties = tool.parameters.get("properties", {}) if tool else {}
        filled = {
            key: spec["default"]
            for key, spec in properties.items()
            if isinstance(spec, dict) and "default" in spec
        }
        filled.update(arguments)
        return filled


def _key(name: str, arguments: Mapping[str, Any]) -> str:
    return f"{name} {json.dumps(arguments, sort_keys=True, default=str)}"


def _without_windows(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in arguments.items() if k not in WINDOW_ARGUMENTS}


def _distance(recorded: Mapping[str, Any], wanted: Mapping[str, Any]) -> float:
    """How far apart two calls' windows are; a missing or non-numeric window is far."""
    total = 0.0
    for name in WINDOW_ARGUMENTS:
        a, b = recorded.get(name), wanted.get(name)
        if isinstance(a, int | float) and isinstance(b, int | float):
            total += abs(a - b)
        elif a != b:
            total += 1e6
    return total
