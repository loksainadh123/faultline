"""The investigation loop: ask the model, run the tools it calls, repeat until it submits.

Plain Python on purpose (ADR 0011): each turn is one provider call; the loop owns the
budgets, the repair retry, the redaction of tool output and the evidence check, so
every guardrail is a line here rather than a framework setting.

Guardrails, in the order they act:
* at most `max_calls_per_step` tool calls run per model turn; extra ones are refused;
* a call identical to an earlier one (same tool, same arguments) is not run again: a
  small model can repeat one call until the step budget is gone, and within one
  investigation the data barely changes;
* every tool result is redacted, cut to `max_result_chars` and fenced as data;
* in the last `steps_notice` turns before the step budget, each reply says how many
  are left;
* when steps, tokens or wall-clock time run out, the model gets one final turn in which
  it can only submit;
* an evidence quote over the schema's length is cut, not rejected (ADR 0016);
* an invalid submission, a turn with no tool call, or a final turn without a
  submission gets one repair request; a second failure ends the investigation as
  failed, so a human takes over;
* a hard timeout of `wall_clock_s + final_turn_s` bounds the whole investigation.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from incident_agent.diagnosis import (
    SUBMIT_TOOL,
    Diagnosis,
    InvalidDiagnosisError,
    clip_quotes,
    parse_diagnosis,
    submit_tool,
)
from incident_agent.llm.base import (
    LLMError,
    LLMProvider,
    Message,
    ModelTurn,
    StopReason,
    ToolCall,
    ToolResult,
    ToolResults,
    ToolSpec,
    Usage,
    UserText,
)
from incident_agent.prompts import (
    FINAL_TURN,
    SYSTEM_PROMPT,
    frame_incident,
    frame_tool_result,
    looks_like_injection,
    repair_request,
    steps_left,
)
from incident_agent.redaction import redact, redact_text
from incident_agent.tools import ToolBackend, ToolServerError
from incident_agent.verifier import Verification, apply_verification, verify

log = logging.getLogger("incident_agent.loop")

_CUT_MARK = " ...[cut by the agent]"
_MAX_STEP_TEXT = 2_000


@dataclass(frozen=True)
class Budget:
    max_steps: int = 10
    max_tokens: int = 150_000
    wall_clock_s: float = 240.0
    # Time the forced final turn may take on top of `wall_clock_s`.
    final_turn_s: float = 60.0
    max_calls_per_step: int = 4
    max_result_chars: int = 16_000
    # From this many turns before the step budget, replies say how many are left.
    steps_notice: int = 3


class Outcome(StrEnum):
    DIAGNOSED = "diagnosed"
    # Failed safely: no usable diagnosis, so the incident goes to a human.
    FAILED = "failed"


@dataclass(frozen=True)
class StepRecord:
    index: int
    stop: StopReason
    usage: Usage
    text: str
    tool_calls: tuple[str, ...]
    duration_ms: float
    final_turn: bool


@dataclass(frozen=True)
class ToolCallRecord:
    step: int
    name: str
    arguments: dict[str, Any]
    tool_call_id: str
    is_error: bool
    content: str
    duration_ms: float
    injection_suspected: bool


@dataclass
class Investigation:
    outcome: Outcome
    # After the evidence check was applied (when enabled); what the incident shows.
    diagnosis: Diagnosis | None = None
    # As the model submitted it, for scoring the model apart from the verifier.
    submitted: Diagnosis | None = None
    verification: Verification | None = None
    steps: list[StepRecord] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    # Why the model was asked to repair its answer (at most once).
    repair_problems: list[str] = field(default_factory=list)
    # Which budget forced the final turn, if one did: "steps", "tokens" or "wall_clock".
    budget_exhausted: str | None = None
    # Evidence quotes of the accepted diagnosis cut to the schema's length.
    quotes_cut: int = 0
    error: str | None = None
    duration_s: float = 0.0

    @property
    def repairs(self) -> int:
        return len(self.repair_problems)


class Investigator:
    def __init__(
        self,
        provider: LLMProvider,
        tools: ToolBackend,
        services: Sequence[str],
        budget: Budget | None = None,
        *,
        apply_verification: bool = True,
        system_prompt: str = SYSTEM_PROMPT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = provider
        self._tools = tools
        self._services = tuple(services)
        self._budget = budget or Budget()
        self._apply_verification = apply_verification
        self._system_prompt = system_prompt
        self._clock = clock

    async def investigate(self, alerts: str) -> Investigation:
        """`alerts` is the incident's alert text; it is redacted before the model sees it."""
        budget = self._budget
        run = _Run(
            self._provider,
            self._tools,
            self._services,
            budget,
            self._apply_verification,
            self._system_prompt,
            self._clock,
            alerts,
        )
        try:
            async with asyncio.timeout(budget.wall_clock_s + budget.final_turn_s):
                await run.loop()
        except TimeoutError:
            run.fail(f"no diagnosis within {budget.wall_clock_s + budget.final_turn_s:g}s")
        except (LLMError, ToolServerError) as exc:
            run.fail(str(exc))
        run.result.duration_s = round(self._clock() - run.started, 3)
        return run.result


class _Run:
    """The state of one investigation."""

    def __init__(
        self,
        provider: LLMProvider,
        tools: ToolBackend,
        services: tuple[str, ...],
        budget: Budget,
        apply_verification: bool,
        system_prompt: str,
        clock: Callable[[], float],
        alerts: str,
    ) -> None:
        self.provider = provider
        self.tools = tools
        self.services = services
        self.budget = budget
        self.apply_verification = apply_verification
        self.system_prompt = system_prompt
        self.clock = clock
        self.started = clock()
        self.result = Investigation(Outcome.FAILED)
        self.messages: list[Message] = [UserText(frame_incident(redact_text(alerts)))]
        # tool_call_id -> the result text the model saw, for the evidence check.
        self.outputs: dict[str, str] = {}
        # (tool, arguments as sorted JSON) -> the tool_call_id of the call that answered
        # it. A call that never reached a tool is not remembered, so it can be retried.
        self.seen: dict[tuple[str, str], str] = {}
        self.final_turn = False

    async def loop(self) -> None:
        submit = submit_tool(self.services)
        listed = await self.tools.list_tools()
        tools = [*listed, submit]
        # With no tools (evaluation variant V0) the only useful move is to submit.
        nudge = (
            "no tool was called; investigate with the tools, then submit"
            if listed
            else f"no tool was called; call {SUBMIT_TOOL}"
        )
        while True:
            turn = await self._ask([submit] if self.final_turn else tools)
            if turn.stop is StopReason.REFUSED:
                self.fail(f"the model declined to answer: {turn.text}".strip())
                return
            submitted = [call for call in turn.tool_calls if call.name == SUBMIT_TOOL]
            if submitted:
                if self._accept(turn, submitted[0]):
                    return
            elif self.final_turn:
                if not self._repair_final_turn(turn):
                    return
            elif turn.tool_calls:
                results = [await self._run_tool(call, i) for i, call in enumerate(turn.tool_calls)]
                self._reply(ToolResults(results))
            elif not self._repair(nudge):
                return

    async def _ask(self, tools: list[ToolSpec]) -> ModelTurn:
        started = self.clock()
        turn = await self.provider.complete(self.system_prompt, self.messages, tools)
        self.messages.append(turn)
        self.result.usage += turn.usage
        self.result.steps.append(
            StepRecord(
                index=len(self.result.steps),
                stop=turn.stop,
                usage=turn.usage,
                text=turn.text[:_MAX_STEP_TEXT],
                tool_calls=tuple(call.name for call in turn.tool_calls),
                duration_ms=_ms(self.clock() - started),
                final_turn=self.final_turn,
            )
        )
        return turn

    def _accept(self, turn: ModelTurn, call: ToolCall) -> bool:
        """Finish with a valid submission; otherwise ask for a repair. True when done."""
        arguments, cut = clip_quotes(call.arguments)
        try:
            diagnosis = parse_diagnosis(arguments, self.services)
        except InvalidDiagnosisError as exc:
            if self.result.repairs >= 1:
                self.fail(f"the diagnosis was still invalid after a repair: {exc}")
                return True
            self._note_repair(str(exc))
            results = [
                ToolResult(c, repair_request(str(exc)), is_error=True)
                if c is call
                else ToolResult(c, "not run: a diagnosis was submitted in the same turn", True)
                for c in turn.tool_calls
            ]
            self._reply(ToolResults(results))
            return False
        if cut:
            log.warning("cut evidence quotes to the schema's length", extra={"quotes": cut})
        self.result.quotes_cut = cut
        self._finish(diagnosis)
        return True

    def _repair(self, problem: str) -> bool:
        """Ask once for a corrected answer; False (and failed) when already asked."""
        if self.result.repairs >= 1:
            self.fail(f"the model stopped without submitting a diagnosis ({problem})")
            return False
        self._note_repair(problem)
        self._reply(UserText(repair_request(problem)))
        return True

    def _repair_final_turn(self, turn: ModelTurn) -> bool:
        """Ask once more for the submission the final turn did not make; False (and
        failed) when a repair was already used."""
        if self.result.repairs >= 1:
            self.fail("the model did not submit a diagnosis in its final turn")
            return False
        self._note_repair("no diagnosis was submitted in the final turn")
        if turn.tool_calls:
            # Every call needs a result before the next user text, on every provider.
            refused = f"not run: the budget is spent, only {SUBMIT_TOOL} can be called"
            results = [ToolResult(c, refused, is_error=True) for c in turn.tool_calls]
            self._reply(ToolResults(results, FINAL_TURN))
        else:
            self._reply(UserText(FINAL_TURN))
        return True

    def _note_repair(self, problem: str) -> None:
        self.result.repair_problems.append(problem)
        log.warning("asked the model to repair its answer", extra={"problem": problem})

    def _reply(self, message: ToolResults | UserText) -> None:
        """Send the next user turn, adding the final-turn notice when a budget is spent."""
        if self.final_turn:
            self.messages.append(message)
            return
        exhausted = self._exhausted()
        left = self.budget.max_steps - len(self.result.steps)
        if exhausted:
            self.final_turn = True
            self.result.budget_exhausted = exhausted
            message = _with_notice(message, FINAL_TURN)
        elif left <= self.budget.steps_notice:
            message = _with_notice(message, steps_left(left))
        self.messages.append(message)

    def _exhausted(self) -> str | None:
        budget = self.budget
        if len(self.result.steps) >= budget.max_steps:
            return "steps"
        if self.result.usage.total >= budget.max_tokens:
            return "tokens"
        if self.clock() - self.started >= budget.wall_clock_s:
            return "wall_clock"
        return None

    async def _run_tool(self, call: ToolCall, position: int) -> ToolResult:
        limit = self.budget.max_calls_per_step
        if position >= limit:
            return ToolResult(call, f"not run: at most {limit} tool calls per turn", True)
        key = (call.name, json.dumps(call.arguments, sort_keys=True, default=str))
        if key in self.seen:
            return ToolResult(
                call,
                f"not run: the same call as {self.seen[key]}, whose result you already have; "
                "use it, call a different tool, or submit",
                is_error=True,
            )
        started = self.clock()
        outcome = await self.tools.call(call.name, call.arguments)
        if outcome.tool_call_id:
            self.seen[key] = outcome.tool_call_id
        # The tool server redacts too; this second pass guards against a tool that
        # forgets, and against secrets in error text.
        content = redact_text(outcome.content)
        cap = self.budget.max_result_chars
        if len(content) > cap:
            content = content[:cap] + _CUT_MARK
        suspicious = looks_like_injection(content)
        if suspicious:
            log.warning(
                "possible prompt injection in tool output",
                extra={"tool": call.name, "tool_call_id": outcome.tool_call_id},
            )
        if outcome.tool_call_id:
            self.outputs[outcome.tool_call_id] = content
        self.result.tool_calls.append(
            ToolCallRecord(
                step=len(self.result.steps) - 1,
                name=call.name,
                arguments=redact(dict(call.arguments)),
                tool_call_id=outcome.tool_call_id,
                is_error=outcome.is_error,
                content=content,
                duration_ms=_ms(self.clock() - started),
                injection_suspected=suspicious,
            )
        )
        framed = frame_tool_result(outcome.tool_call_id, content, is_error=outcome.is_error)
        return ToolResult(call, framed, outcome.is_error)

    def _finish(self, diagnosis: Diagnosis) -> None:
        verification = verify(diagnosis, self.outputs)
        self.result.outcome = Outcome.DIAGNOSED
        self.result.submitted = diagnosis
        self.result.verification = verification
        self.result.diagnosis = (
            apply_verification(diagnosis, verification) if self.apply_verification else diagnosis
        )

    def fail(self, error: str) -> None:
        self.result.outcome = Outcome.FAILED
        self.result.error = redact_text(error)
        self.result.diagnosis = None


def _with_notice(message: ToolResults | UserText, notice: str) -> ToolResults | UserText:
    """`message` with `notice` after it, in the same user turn."""
    if isinstance(message, ToolResults):
        text = f"{message.text}\n\n{notice}" if message.text else notice
        return ToolResults(message.results, text)
    return UserText(f"{message.text}\n\n{notice}")


def _ms(seconds: float) -> float:
    return round(seconds * 1000, 1)
