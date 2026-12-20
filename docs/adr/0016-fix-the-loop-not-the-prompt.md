# 0016. After the baseline, fix the loop's mechanics, not the prompt

- Status: Accepted
- Date: 2026-12-20

## Context

The replay of all 28 recorded incidents with V0–V3 (`20261217T153131Z-replay.json`,
made after ADR 0015) and the live batch (`20261215T164811Z-live.json`) show where
the agent loses runs:

| | V1 | V2 | V3 | V3 live |
|---|---|---|---|---|
| Hit the 10-step budget (right) | 7 (1) | 10 (4) | 15 (7) | 14 (3) |
| Finished on its own (right) | 21 (8) | 18 (13) | 13 (10) | 14 (12) |
| No diagnosis: a quote over 200 characters | 4 | 2 | 3 | 2 |
| No diagnosis: text in the forced final turn | 0 | 0 | 1 | 2 |
| Named a service for its database, or back | 2 | 3 | 2 | 6 |

Runs forced to answer were right much less often. That is a correlation: hard
incidents also take more steps. There is no held-out set. The same 28 incidents
are both what the fixes are chosen from and what the fixes are measured on.

## Decision

- **Change only the loop's mechanics.** These faults hit every scenario the same
  way and are fixed in code:
  - **A quote over the schema's 200 characters is cut, not rejected.** Rejecting
    one quote threw away the whole diagnosis after the single repair. The start of a
    quote copied exactly is still copied exactly, so the evidence check (ADR 0013)
    judges a cut quote as it would the whole one. Each cut is counted
    (`quotes_cut`) and logged.
  - **A forced final turn without a submission gets the one repair request** that
    every other turn already gets. Its tool calls are answered "not run", since
    every provider needs a result for each call.
  - **The last 3 turns before the step budget say how many are left.** The model
    can then choose when to answer. The budget itself stays at 10 steps, so the
    quota a run needs does not grow.
- **Leave the prompt alone.** The service/database confusion could be fixed with a
  prompt rule. That rule would be tuned on the same 28 incidents it is then scored
  on, and the score would overstate how it works on a new fault. It stays an open
  weakness in `EVALS.md`.
- **Measure V3 only, in a new report.** V3 is the deployed agent; one day of free
  quota covers it. The V0–V3 comparison stays as it was measured. All four ran the
  same loop, so it is still a fair comparison of the variants.

## Consequences

- The two malformed `tool_call_id` failures are not addressed; they are too rare to
  justify a rule.
- With 28 runs, a change of a few right answers is inside run-to-run noise (the 95%
  intervals are about ±18 points). The counts the fixes aim at are the clearer
  signal: runs with no diagnosis, and runs that hit the step budget.
- A cut quote can drop the part of a long quote that mattered. The evidence check
  still requires the rest to be real, so it cannot make a made-up quote pass.

## Alternatives considered

- **Raise the step budget to 14.** It costs more requests per run and only moves the
  point where the answer is forced.
- **Allow two repairs.** Every extra repair is another request, and a model that
  keeps breaking the schema is better handed to a human.
- **Tune the prompt with the failures in view.** Likely a higher score on these 28
  incidents, but not one that says much about new ones.
