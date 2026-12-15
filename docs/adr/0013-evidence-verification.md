# 0013. Evidence verification: cited ids must exist and quoted values must appear

- Status: Accepted
- Date: 2026-12-15

## Context

A diagnosis is useful only if a human can trust its evidence. The spec asks
for each evidence item to reference a real `tool_call_id`, and for code to
check that the cited values appear in that tool's output. Unverifiable
evidence lowers confidence, and the rate of it is recorded as the
hallucinated-evidence rate. The check runs on text the model saw, which is
JSON from the tool server, redacted and possibly cut by the agent.

## Decision

- **Each evidence item is `{tool_call_id, observation, quotes[1..5]}`.** The
  quotes are values copied from the cited result. The observation is prose
  and is not checked.
- **An item is verified when the id belongs to a call in this investigation
  and every quote appears in that call's output:**
  - text matches as a substring, ignoring case and runs of whitespace, in the
    raw output or in any string value of the parsed JSON (so a quote from a
    log line with escaped quotes still matches);
  - text quotes shorter than 3 characters never match;
  - a number matches any number in the output that rounds or truncates to it
    at the precision quoted, so "0.46" matches 0.4612 and 0.4689, but "0.47"
    does not match 0.4612;
  - a quote cited against the wrong call fails, even if it is true elsewhere.
- **Effect:** confidence is multiplied by the share of verified items, and
  any unverified item, or no evidence at all, sets `needs_human`.
- **Both versions are kept.** The submitted diagnosis and the checked one are
  both stored, with each item's result and the reason it failed.
- **The check always runs. Applying it can be switched off**
  (`APPLY_VERIFICATION=false`), so evals can measure the model with and
  without it (variant V3 in Phase 6).

## Consequences

- A hallucinated id or value is caught deterministically, at no model cost.
  In live runs it caught the model quoting the alert's own text while citing
  a tool call that never contained it.
- The check proves a value was in the output, not that the reasoning about it
  is right. A true number can still support a wrong conclusion.
- Number matching is lenient on purpose. A coarse quote ("0.5", or a short
  integer) matches many outputs. The prompt asks for values as written, and
  evals report the rate rather than relying on it alone.
- A quote of the alert text cannot be verified, since the alert is not a tool
  result. The model is told to cite tool results only.

## Alternatives considered

- **An LLM judge.** It can judge reasoning, but it costs a second model call
  per diagnosis, can hallucinate itself, and isn't reproducible in replay
  mode.
- **Exact string matching only.** Simpler, but it rejects faithful quotes
  that differ in case, whitespace or rounding, which would inflate the
  hallucination rate with false alarms.
- **Checking ids only.** That is cheap, but a real id with an invented value
  would pass.
