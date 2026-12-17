# 0014. Evals: record incidents live, score agent variants in replay

- Status: Accepted
- Date: 2026-12-15

## Context

The spec asks the harness to compare four agent variants (V0–V3) on injected
faults with known root causes, and to report accuracy, time, cost,
hallucinated evidence and red-herring resistance. A live run is expensive on
this laptop: each fault needs a clean baseline, minutes of waiting for the
alert, and up to ten minutes of recovery, with nearly the whole stack up
(ADR 0008). The Gemini free tier allows a few hundred requests a day. Running
every variant live, on every scenario, several times would take days of
laptop time and quota, and no two runs would see the same incident.

## Decision

- **Live mode records; replay mode compares.** `evals live` runs one scenario
  at a time inside `chaos run`'s guarantees (clean baseline, automatic
  revert, full recovery). While the fault is still in, it:
  - waits for Alertmanager's alerts, then 30 s more, as the agent does;
  - investigates with the live variants (V3 by default) through the real
    MCP tools, recording every call;
  - records a sweep of about a hundred standard calls (every metric template
    for every service, every log source at three levels, lag, slow spans,
    deploys, one runbook search per category);
  - saves the alerts, tool schemas and results as a fixture.

  `evals replay` then runs any variant against any fixture, with no Docker.
- **Replay answers from the recording, and says when it can't.** An exact
  call (after filling in schema defaults) gets its recorded result. A call
  that differs only in its time window or limit gets the closest recording.
  Anything else gets an error result, and the report counts these misses, so
  how faithful a replayed score is gets measured, not assumed.
- **The variants differ in one thing each:** V0 has no tools, V1 adds the
  tools except runbook search, V2 adds runbook search, V3 adds the
  topology-aware prompt and applies evidence verification. The loop, its
  budgets and its guardrails are the same for all four. Verification is
  measured for every variant; only V3 acts on it.
- **Fixtures are plain JSON in the repository,** after the agent's own
  redaction pass, so the secret scanner reads them like any other file and CI
  can replay them. The first recording (provider-errors, 113 tool results)
  was 254,480 bytes, or 31,129 gzipped; 28 fixtures at that size are about
  7 MB, small enough to keep uncompressed and readable in a diff.
- **Scoring rules are fixed in code** (`evals/scoring.py`): a run with no
  diagnosis counts as wrong, accuracy is judged on what the model submitted,
  rates carry 95% Wilson intervals. A fault that raised no alert is a
  detection miss, reported apart from the agent's accuracy.
- **A provider failure stops the session and is not scored.** A spent quota
  says nothing about the agent. Reports are saved after every run and can be
  continued (`--resume`, `--append`).

## Consequences

- Variants are compared on the same incidents, which removes the biggest
  source of noise between them, and replay costs only model calls.
- Replay is only as good as the recording. A variant that asks a question the
  live run didn't (a log search for an unusual text, a trace id) gets an
  error the live stack would not have given. The miss rate is in every
  report. Free-text runbook queries turned out to be most of the misses;
  ADR 0015 works those out from a snapshot of the runbook index instead.
- Live time to diagnosis exists only for the variants run live. Replayed
  runs report how long the model took, not how long detection took.
- Fixtures carry real log lines, so the secret scanner sees them. Consumers
  log Kafka keys (order ids) as `key=<uuid>`, which gitleaks' generic rule
  flags; `.gitleaks.toml` allows exactly that shape and nothing else (or the
  start of such a UUID, where gitleaks' chunked read cuts a long line).
- Results from a non-deterministic model vary between runs. Repeats and the
  intervals make that visible; they do not remove it.

## Alternatives considered

- **Everything live.** The most faithful, but each variant would see a
  different incident, and days of laptop time and quota would buy few runs.
- **Replay only the agent's own calls.** Smaller fixtures, but V0–V2 ask
  different questions than V3 and would mostly miss.
- **Synthetic tool outputs.** Cheap and controllable, but the point of the
  harness is that the evidence comes from a real system under a real fault.
- **An LLM judge for accuracy.** Ground truth is known exactly (service and
  category), so string comparison is exact, free and reproducible.
