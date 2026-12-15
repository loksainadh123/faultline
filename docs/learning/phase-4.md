# Phase 4: MCP tool server, learning notes

## What we built

A tool server that gives the coming incident agent its evidence, and nothing
more (ADR 0009). It serves eight read-only tools over MCP: metrics, Kafka lag,
logs, traces, deploys, the service topology and a search over ten runbooks
(ADR 0010). Every argument is bounded, and every call is time-limited,
size-limited, redacted and logged. Every result carries a `tool_call_id` that
a diagnosis can cite.

```mermaid
flowchart LR
  agent[agent, Phase 5] -->|MCP over HTTP :8087| mw[middleware: call id, unknown args, log line]
  mw --> sdk[SDK: JSON Schema validation]
  sdk --> wrap[wrapper: timeout, redaction, size cap]
  wrap --> tools[8 tools]
  tools -->|templates| prom[Prometheus]
  tools -->|LogQL built here| loki[Loki]
  tools --> tempo[Tempo]
  tools -->|mcp_reader, read-only| pg[(Postgres: deploys, runbook_chunks)]
  tools -->|query embedding| gem[Gemini, or hashing]
  idx[runbook-indexer, one-shot] -->|runbook_indexer role| pg
  idx --> gem
  rb[runbooks/*.md] --> idx
```

| Piece | Where | What it shows |
|---|---|---|
| Tool framework | `mcp-observability/src/mcp_observability/toolkit.py` | the two layers every call goes through; `tool_call_id`; size cap that drops list items |
| Redaction | `redaction.py` | secrets by key name and by shape, Luhn-checked card numbers, emails |
| Metric templates | `metrics.py`, `prometheus.py` | 15 named PromQL templates; "nothing failed" reads as 0, not as no data |
| Logs, traces | `loki.py`, `tempo.py` | LogQL built from enums and a literal filter; traces reduced to what a diagnosis needs |
| Deploys | `deploys.py`, `db.py`, `infra/postgres/mcp-reader.sql` | a role that can read one table, in read-only transactions |
| Runbook search | `runbooks.py`, `embeddings.py`, `indexer.py`, `runbook_search.py`, `infra/postgres/runbook-index.sql` | chunking, two embedders, incremental indexing, cosine search |
| Server | `server.py`, `Dockerfile` | stateless HTTP, Host allowlist, concurrency cap |
| Live checks | `scripts/smoke-mcp.sh`, `scripts/check_mcp_tools.py` | every tool against the real stack, database roles, the 503 cap, retrieval quality |
| Make targets | `make up-agent`, `make index-runbooks`, `make test-mcp`, `make test-mcp-live` | |

| Tool | Backend | Arguments (all bounded) |
|---|---|---|
| `get_service_topology` | `topology.yaml` | none |
| `query_metrics` | Prometheus | template (15), service, minutes ≤ 60 |
| `get_kafka_lag` | Prometheus | consumer group, minutes ≤ 60 |
| `search_logs` | Loki | container (from a list), level, literal text ≤ 200 chars, minutes, limit ≤ 100 |
| `get_trace` | Tempo | trace id (hex) |
| `find_slow_spans` | Tempo | service, minimum duration ≤ 60 s, errors only, minutes |
| `get_recent_deploys` | Postgres | service (or all), hours ≤ 168 |
| `search_runbooks` | Postgres + embedder | query 3–300 chars, limit ≤ 5 |

## Key concepts

**MCP is a contract between a model and tools.** The server lists each tool
with a name, a description and a JSON Schema for its arguments. The model
picks a tool and fills in the arguments, and the server runs it. The schema
is the first defence: an enum can't be talked into being something else.

**Questions, not query languages.** The model never writes PromQL or LogQL.
It asks for `http_error_ratio` of `payment-service` over 15 minutes, and the
server writes the query. That removes expensive or malformed queries and
query injection, at the price of only being able to ask what the templates
cover.

**Two layers, because the SDK sits between them.** The SDK validates the
arguments and silently drops ones the tool doesn't declare. So the
middleware, which runs before the SDK, assigns the call id and rejects
unknown arguments loudly. The wrapper, which runs inside the call, enforces
the timeout and the size cap and redacts. Validation errors from the SDK get
the call id too, so every outcome is traceable to one log line.

**Evidence must be citable.** Each result's `tool_call_id` is also in the
server's log line for that call. In Phase 5, a claim in a diagnosis without
an id that the server actually issued is not evidence.

**Tool output is untrusted input.** Logs contain whatever the services
wrote, including text that looks like instructions. Redaction removes
secrets and personal data before results leave the server. It does not
remove instructions; the server's instructions tell the model that results
are data, and Phase 5 treats them that way.

**Least privilege, three ways.** `mcp_reader` can read the deploy log and
the runbook index. `runbook_indexer` can change rows of the index and read
nothing else. Both are NOINHERIT and have statement timeouts. The tables
belong to `faultline_svc`, so neither role can drop or alter them. The live
smoke test checks each "cannot".

**Embeddings and cosine search.** An embedding model turns text into a
vector, and texts about the same thing land close together. pgvector's
`<=>` is cosine distance, and the search orders by it. With 70 rows per
model an exact scan is cheap, so there is no approximate index.
`gemini-embedding-2` takes no task type, so the query and the documents get
different text prefixes instead.

**Vectors from different models can't be compared.** Each row records which
embedder made it, and a search reads only its own model's rows. Switching
from hashing to Gemini can't silently mix the two.

**The hashing trick.** With no API key, each word and word pair is hashed to
one of 768 buckets with a random sign. It works as a keyword match with a
vector shape: good enough to keep the stack and CI working, not good enough
to rely on (measured below).

**Respecting a free tier.** A client-side limiter (30 requests a minute)
spaces out calls. A 429 is retried after the delay the server asks for
(`Retry-After`, or `retryDelay` in the body), with exponential backoff
otherwise. Inside a tool call, a long wait is reported to the agent, not
waited out.

**Back-pressure instead of queueing.** uvicorn's `--limit-concurrency`
answers 503 when too many connections are open. A refused call costs a
retry. A queued burst could push the container past its memory limit, and
with swap off (ADR 0008) that means an OOM kill.

**A labelled series that first appears at 1 has no rate.** prometheus_client
and Micrometer create a labelled series on first use. After a restart, the
first error creates its series already at 1, and `rate()` needs two samples
with an increase between them. So the first failure after a restart was
invisible. The consumer counters are now created at 0. HTTP status series
can't be, because the statuses aren't known in advance.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Named templates, not raw PromQL/LogQL | asking anything the backends can answer | no injection, no runaway queries, arguments a schema can check |
| Own container over HTTP, not stdio | one fewer container | own memory limit, testable with curl, restarts don't break the agent |
| Stateless HTTP, JSON responses | streaming and server-pushed notifications | every call stands alone |
| One database connection per call | a few ms per call | no idle connections against a 60-connection limit |
| 3 concurrent calls, 503 beyond | throughput in a burst | a container that stays under its 96 MiB limit |
| pgvector in the existing Postgres | a purpose-built vector store | no new container |
| Hashing fallback | search quality without a key | a stack and CI that work with no key |
| One section per chunk | fewer, larger rows | hits the agent can use directly |
| Indexer as a one-shot job | indexing on server start | no write access for the server, no re-embedding on restart |

## What broke, and what it taught

Each of these came from a test, a live run or a measurement.

- **"No errors" read as "no data".** The error-ratio templates divided
  failures by total, and with no failures there was no failure series at
  all, so the result was empty. A fake Prometheus in the unit tests didn't
  show it; the live run did. A missing part now counts as 0.
- **A hand-built error result broke the client.** Rejecting an unknown
  argument returned a result missing a field the protocol requires. Results
  are now built from the SDK's own types.
- **Card-shaped timestamps.** A mutation check (break a safeguard, see if a
  test fails) found a redaction test that passed for the wrong reason: its
  sample timestamps were valid card numbers. All five mutations are now
  caught.
- **Fake credentials tripped the secret scan.** CI's gitleaks flagged a
  made-up AWS key and private-key headers in the redaction tests. They are
  now built at runtime, so no credential-shaped string is in the repo.
- **A level filter that hid infrastructure logs.** Loki marks most postgres,
  redis and redpanda lines with an unknown level, so any level filter
  silently dropped them. The tool description now says so: an agent can't
  work around what it isn't told.
- **A missing password that exited 0.** In the role script, psql's `\quit`
  exits with success, so a missing password would have looked like a
  successful setup. It raises an error now.
- **The indexer loaded the MCP SDK for nothing.** Measured at 81 of its
  96 MiB, 32 of them for an SDK it never used, pulled in by one exception
  class. Moving that class out brought it to 54–62 MiB. A test now checks
  that the indexer doesn't import the SDK.
- **A burst reached the memory limit.** Eight concurrent large calls took
  the server's cgroup to its 96 MiB limit. It wasn't killed, but there was
  no margin. Hence the concurrency cap.
- **The first failure after a restart had no rate.** Found when
  `consumer_error_ratio` showed no data after notification-service was
  redeployed (see "Key concepts"). Fixed for consumer counters; a known gap
  for HTTP series.
- **zsh doesn't split words.** An ad-hoc check ran `$C stop` with `C` holding
  a command, which zsh treats as one word. The stop never happened, and the
  first result was discarded as meaningless. Checks like that now go in bash
  scripts.

## Measured in this phase

Laptop only (Apple Silicon, 8 GB, OrbStack), against the live stack.

- **Tests:** `make test-mcp` runs 225 tests at 100% line and branch coverage
  (the requirement is 80%). Each commit was also tested on its own.
- **Every metric template returns data**: 15 templates over 40
  template/service pairs, 40 of 40 (4a).
- **Runbook retrieval**, ten questions written before measuring, one per
  category:

  | Embedder | Right runbook first | In the top 3 |
  |---|---|---|
  | gemini-embedding-2/768 | 9 of 10 | 9 of 10 |
  | hashing-v1/768 (live, and in CI) | 6 of 10 | 7 of 10 |

  Gemini's miss was a config_error question, answered with
  dependency_latency. The same author wrote the runbooks, the scenarios and
  the questions, so these scores flatter the system (ADR 0010).
- **Search latency** with Gemini: about 425 ms per call. A second call
  within 2 s waits for the client-side rate limit.
- **Indexing**: 70 sections in one batch request. With nothing changed, a
  re-run embeds 0 in 2.7 s.
- **Memory of the MCP server** (limit 96 MiB):
  - 56–66 MiB idle, measured across the slices.
  - Before the cap, an 8-way burst took the cgroup to its 96 MiB limit,
    with 75 MiB anonymous memory and no OOM kill.
  - With the cap, 65 calls fired at once all completed in 11 s, after 307
    retries on 503. The docker stats peak was 82.2 MiB and anonymous memory
    67 MiB. The cgroup peak still touches 96 MiB, but that is page cache,
    which the kernel reclaims.
  - Under steady load with every tool called once a minute: 55–70 MiB,
    and 79 MiB of anonymous memory afterwards. That leaves 17 MiB below the
    limit, the margin the cap protects.
- **The whole stack, core + obs + agent**, under k6 at 2 orders/s: 1.7–1.8 GiB
  in use against 3.48 GiB of limits, with no swap and no OOM kill anywhere
  (`docs/RESOURCES.md`). Gemini search gave the same 9 of 10 in all three
  rounds.

## Known gaps

- **HTTP series after a restart.** The first failing HTTP request after a
  restart creates its status series at 1, so `http_error_ratio` misses it.
  The same holds for the Java services (Micrometer). The live smoke test
  sends two orders one scrape apart to cover it. Fixing it for real was not
  attempted in this phase.
- **The agent's client must retry on 503** (Phase 5).
- **Retrieval is measured on ten questions** by the author of the runbooks.
  Phase 6 measures what matters: whether runbooks change the agent's
  diagnosis on the scenarios.
- **Redaction is pattern-based.** It catches secrets by key name and shape,
  cards and emails. A secret with no recognisable key or shape gets
  through.
- **Phase 6 memory:** core + obs + chaos + agent with k6 running would come
  to 3,664 MiB of limits (a sum, not a measurement), over the 3.5 GiB
  budget. A fix will be proposed and agreed in Phase 6.

## Likely interview questions

**Why not let the model write PromQL?**
Because the model is the least trusted part of the system. A free-form query
can be expensive, wrong in a way that looks right, or shaped by text from a
log line. A template name and a service from an enum can be validated
completely. The cost is coverage: the agent can only ask what the templates
offer, and adding one is a reviewed code change.

**How do you make sure a tool can't write?**
In layers. There is no write code in the server. The database role has only
SELECT and runs read-only transactions by default. The HTTP backends are
only queried. The tests check that the role can't write, even inside a
transaction that asks to be read-write.

**What's a `tool_call_id` for?**
Accountability. Every result has one, and the server logs it with the tool,
arguments, duration and outcome. When the agent says "payment errors rose
at 14:02", the claim must cite the call that showed it. Phase 5 rejects
claims that cite nothing, or an id the server never issued.

**How does this defend against prompt injection?**
Partly. Tool output is treated as data. Redaction keeps secrets out of the
prompt, the tools can't write, and the agent will need human approval for
any action (Phase 7). So an injected instruction can at worst mislead the
diagnosis, not change the system. Detecting injected text itself is not
solved here.

**Why does search have a fallback that's clearly worse?**
So the stack runs with no API key: in CI and for anyone who clones it. Every
row and every result says which model produced it. So a hashing result is
never mistaken for a Gemini one, and evals record which was used.

**Why no vector index?**
70 rows per model. An exact scan is fast at that size, and an approximate
index (HNSW, IVFFlat) would trade accuracy for speed the system doesn't
need. It's worth revisiting around 10,000 rows.

**Why cap concurrency instead of raising the memory limit?**
Every MiB of limit comes out of a 3.5 GiB budget shared with the rest of the
stack, and the agent calls tools a few at a time. Refusing a burst with a
503 the client retries costs milliseconds; an OOM kill costs the whole
investigation.

## What would change at 100× scale

- **Authentication and per-agent quotas** on the tool server (today it binds
  to 127.0.0.1 and trusts its caller).
- **Templates per team**, owned next to the dashboards and alerts that use
  the same queries, so the agent and humans read the same signals.
- **Runbooks from a real wiki**, re-indexed on change, with an ANN index and
  evaluation on real past incidents instead of the author's own questions.
- **A connection pooler** (PgBouncer) rather than a connection per call,
  once tool traffic is steady.
- **A secrets scanner on tool output** that learns the organisation's
  credential formats, on top of the generic patterns.
