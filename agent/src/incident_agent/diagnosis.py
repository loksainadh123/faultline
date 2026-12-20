"""The agent's answer: a `Diagnosis`, submitted through the `submit_diagnosis` tool.

Submitting through a tool, rather than asking for JSON in the reply text, lets every
provider's native tool calling deliver the arguments as structured data. The schema is
the Pydantic model's own, so what the model is told and what is validated cannot drift.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from incident_agent.llm.base import ToolSpec
from incident_agent.llm.schema import inline_refs

SUBMIT_TOOL = "submit_diagnosis"
MAX_QUOTE_CHARS = 200


# The spec's fixed list, kept equal to chaos/src/chaos/scenario.py by a test. The
# docstring is not a comment: it becomes the description the model reads.
class Category(StrEnum):
    """The kind of failure at the root cause (not the symptoms it causes elsewhere)."""

    DEPENDENCY_LATENCY = "dependency_latency"
    DEPENDENCY_DOWN = "dependency_down"
    BAD_DEPLOY = "bad_deploy"
    RESOURCE_EXHAUSTION = "resource_exhaustion"
    POISON_MESSAGE = "poison_message"
    CONSUMER_STALL = "consumer_stall"
    CONFIG_ERROR = "config_error"
    CASCADING_FAILURE = "cascading_failure"
    EXTERNAL_PROVIDER_DEGRADED = "external_provider_degraded"
    CAPACITY = "capacity"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Service = Annotated[str, Field(min_length=1, max_length=64)]


class Evidence(_Strict):
    tool_call_id: Annotated[
        str,
        Field(
            min_length=1,
            max_length=64,
            description="The tool_call_id of the tool result this evidence comes from.",
        ),
    ]
    observation: Annotated[
        str, Field(min_length=1, max_length=500, description="What the result shows.")
    ]
    quotes: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=MAX_QUOTE_CHARS)]],
        Field(
            min_length=1,
            max_length=5,
            description=(
                # Whether the quotes are checked is the prompt's to say: evaluation
                # variants V0-V2 run without that claim (Phase 6).
                "Values copied exactly from that tool result (a number, a log text, a "
                "name), each from a single field."
            ),
        ),
    ]


class Candidate(_Strict):
    service: Service
    category: Category


class Diagnosis(_Strict):
    root_cause_service: Annotated[
        str,
        Field(
            min_length=1,
            max_length=64,
            description="The topology node at fault, which may be a database, cache or provider.",
        ),
    ]
    category: Category
    confidence: Annotated[float, Field(ge=0, le=1)]
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    evidence: Annotated[list[Evidence], Field(max_length=10)]
    suggested_action: Annotated[
        str,
        Field(
            min_length=1,
            max_length=500,
            description="The mitigation from the matching runbook; a human approves it.",
        ),
    ]
    needs_human: Annotated[
        bool, Field(description="True when the evidence is thin, conflicting or the fault is new.")
    ]
    # The spec scores top-2 accuracy, which needs a ranked second guess.
    alternative: Annotated[
        Candidate | None,
        Field(description="The next most likely cause, if there is a plausible one."),
    ] = None


def submit_tool(services: Sequence[str]) -> ToolSpec:
    """The pseudo-tool the model calls to answer; services become an enum in its schema."""
    schema = inline_refs(Diagnosis.model_json_schema())
    names = sorted(services)
    schema["properties"]["root_cause_service"]["enum"] = names
    alternative = schema["properties"]["alternative"]
    for option in alternative["anyOf"]:
        if option.get("type") == "object":
            option["properties"]["service"]["enum"] = names
    return ToolSpec(
        name=SUBMIT_TOOL,
        description=(
            "Submit the final diagnosis. Call it once, when the evidence is gathered; "
            "every evidence item must cite a tool_call_id from this investigation."
        ),
        parameters=schema,
    )


class InvalidDiagnosisError(ValueError):
    """The submitted arguments do not form a valid diagnosis; the message says why."""


def clip_quotes(arguments: Mapping[str, Any]) -> tuple[Mapping[str, Any], int]:
    """Cut each evidence quote longer than MAX_QUOTE_CHARS; returns the arguments and
    how many quotes were cut.

    The model often ignores the schema's length limit, and rejecting the whole
    diagnosis for it cost whole runs in Phase 6 (ADR 0016). The start of a quote copied
    exactly is still copied exactly, so the evidence check judges a cut quote as it
    would the full one. Anything not shaped like evidence is left to the validation.
    """
    evidence = arguments.get("evidence") if isinstance(arguments, Mapping) else None
    if not isinstance(evidence, list):
        return arguments, 0
    cut = 0
    items: list[Any] = []
    for item in evidence:
        quotes = item.get("quotes") if isinstance(item, Mapping) else None
        if isinstance(quotes, list):
            long = sum(1 for q in quotes if isinstance(q, str) and len(q) > MAX_QUOTE_CHARS)
            if long:
                cut += long
                clipped = [q[:MAX_QUOTE_CHARS] if isinstance(q, str) else q for q in quotes]
                item = {**item, "quotes": clipped}
        items.append(item)
    if not cut:
        return arguments, 0
    return {**arguments, "evidence": items}, cut


def parse_diagnosis(arguments: Mapping[str, Any], services: Sequence[str]) -> Diagnosis:
    try:
        diagnosis = Diagnosis.model_validate(arguments)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in error['loc']) or 'arguments'}: {error['msg']}"
            for error in exc.errors()
        )
        raise InvalidDiagnosisError(problems[:1000]) from None
    known = set(services)
    unknown = [
        name
        for name in (
            diagnosis.root_cause_service,
            diagnosis.alternative.service if diagnosis.alternative else None,
        )
        if name is not None and name not in known
    ]
    if unknown:
        raise InvalidDiagnosisError(
            f"not a node in the topology: {', '.join(unknown)}; use one of: "
            + ", ".join(sorted(known))
        )
    alternative = diagnosis.alternative
    if alternative and (alternative.service, alternative.category) == (
        diagnosis.root_cause_service,
        diagnosis.category,
    ):
        # Seen live: a second guess equal to the first says nothing, and is not worth
        # a repair turn.
        return diagnosis.model_copy(update={"alternative": None})
    return diagnosis
