"""The four agent variants the harness compares (spec 3.6, brief section 4).

Each adds one thing to the one before, so a difference in the scores can be put down to
that one thing. The loop itself (budgets, one repair, the repeated-call guard, redaction)
is the same for all four: it is the harness the model runs in, not the experiment.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from incident_agent.prompts import system_prompt

RUNBOOK_TOOL = "search_runbooks"


@dataclass(frozen=True)
class Variant:
    name: str
    description: str
    use_tools: bool
    runbooks: bool
    # The topology-aware reasoning guidance in the prompt.
    reasoning: bool
    # Whether unverified evidence lowers confidence and sends the incident to a human.
    # The evidence is checked for every variant either way: that is how the
    # hallucinated-evidence rate is measured.
    apply_verification: bool

    @property
    def prompt(self) -> str:
        return system_prompt(
            tools=self.use_tools,
            runbooks=self.runbooks,
            reasoning=self.reasoning,
            checked=self.apply_verification,
        )

    def allowed_tools(self, available: Sequence[str]) -> list[str]:
        if not self.use_tools:
            return []
        return [name for name in available if self.runbooks or name != RUNBOOK_TOOL]


VARIANTS: dict[str, Variant] = {
    v.name: v
    for v in (
        Variant("V0", "alert text only, no tools", False, False, False, False),
        Variant("V1", "tools, no runbooks", True, False, False, False),
        Variant("V2", "tools + runbook search (RAG)", True, True, False, False),
        Variant(
            "V3",
            "V2 + evidence verification + topology-aware reasoning (the deployed agent)",
            True,
            True,
            True,
            True,
        ),
    )
}


def parse_variants(names: str) -> list[Variant]:
    """Turns "V0,V3" into those variants, in the order given."""
    chosen = [name.strip().upper() for name in names.split(",") if name.strip()]
    unknown = [name for name in chosen if name not in VARIANTS]
    if unknown or not chosen:
        raise ValueError(
            f"unknown variant(s) {unknown or names!r}; choose from {', '.join(VARIANTS)}"
        )
    return [VARIANTS[name] for name in chosen]
