# 0015. Replay works out runbook searches from an index snapshot

- Status: Accepted
- Date: 2026-12-17

## Context

The first full replay (112 runs, 28 fixtures × V0–V3) had 232 replay misses,
and 165 of them were `search_runbooks` calls. The agent writes its own
questions (the misses held 107 different ones), and a recording holds only the
questions asked live. Each miss returned an error and cost the agent a step:
V2 and V3 ran out of steps on 25 and 22 of 28 replayed runs, against 14 of 28
for V3 live. So V3 scored 8/28 replayed against 15/28 live. The variants that
search runbooks were measured against the recording's gaps more than against
each other.

Unlike the other tools, `search_runbooks` reads nothing from the running
stack. It embeds the question and ranks the runbook sections, which are files
in this repository, by cosine similarity in pgvector (ADR 0010). The runbooks
have not changed since they were indexed, long before the recordings.

## Decision

- **Replay answers a runbook search the recording lacks by doing the same
  ranking itself.** The order is: the exact recording (what the live agent
  saw), then the computed answer, then the existing fallbacks. A computed
  answer is counted as `computed` in every result and report, never as an
  exact match.
- **Two committed files under `evals/runbook-index/`** (not under
  `fixtures/`, where every file is read as an incident):
  - `index.json`: each section's runbook, heading, text hash and vector;
  - `queries.json`: the vector of every question embedded so far.

  Vectors are stored as 32-bit floats, as pgvector stores them. A cached
  question needs no key and no network. A new one costs one Gemini embedding
  request and then joins the cache, so a later replay of the same run does not
  depend on the API.
- **The result is built with the MCP server's own code:** its result model,
  redaction and size cap, rendered as the agent's MCP client renders it. So
  evals takes `mcp-observability` as a path dependency, as it does the agent
  and the fault injector. No new third-party package came with it.
- **Checked before use.** `make eval-index-runbooks` rebuilds the snapshot
  only if a runbook changed, and recomputes every runbook search the fixtures
  recorded. Measured on 2026-12-17: 327 of 327 recorded searches (51 distinct
  questions) came out byte for byte identical, largest score difference
  0.000. The check cost 52 embedding requests; a second run cost none.
- **Guards:**
  - Replay refuses a snapshot whose section hashes no longer match
    `runbooks/*.md`, or whose model differs from the cache's or the
    embedder's.
  - An embedding failure (a spent quota) stops the session unscored, like a
    model failure.
  - The fake model never embeds, so `make eval-smoke` stays key-free and
    never writes the cache.

## Consequences

- Most of the replay misses go away. What remains are calls that do depend on
  the incident (an unusual log search, a trace id from a log line), which stay
  honest misses.
- The 6d baseline replay was made before this. Its V2 and V3 scores are not
  comparable with replays made after, so every variant is replayed again into
  a new report.
- The two files add about 510 KB to the repository (299 KB index, 211 KB for
  51 questions). The cache grows by about 4 KB per new question, and replays
  commit it with their report.
- Editing a runbook makes old replays unrepeatable as they were: the snapshot
  is rebuilt, and the questions are ranked against the new text.

## Alternatives considered

- **Run Postgres and the MCP server during replay.** Exact by construction,
  but replay would need Docker again, which is what ADR 0014 avoids.
- **Match a new question to the closest recorded one.** No network, but which
  recorded question is "closest" needs embeddings anyway, and a wrong match
  returns sections the live tool would not have returned.
- **The hashing embedder at replay time.** Key-free, but it ranks by shared
  words, not meaning, so it would answer differently from the live tool.
- **Accept the misses and compare variants only live.** Faithful, but it
  costs the laptop time and quota that ADR 0014 exists to save.
