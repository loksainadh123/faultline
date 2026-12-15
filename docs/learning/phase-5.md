# Phase 5: incident agent, learning notes

## What we built

The agent that receives Alertmanager's webhooks, groups alerts into
incidents, investigates each incident with an LLM through the eight read-only
MCP tools, and stores a structured diagnosis whose evidence code checks
(ADRs 0011–0013). It never acts: the diagnosis names a suggested action from a
runbook, and Phase 7 puts actions behind human approval.

```mermaid
flowchart LR
  am[Alertmanager] -->|POST /alerts| api[API :8086]
  api -->|place: repeat / join / new| store[(Postgres: agent db)]
  api -->|schedule after 30 s settle| worker[worker, one at a time]
  worker --> loop[investigation loop]
  loop <-->|native tool calls| llm[LLM provider: gemini / anthropic / ollama / fake]
  loop -->|redact, cap, fence| tools[MCP client] -->|HTTP :8087| mcp[MCP server]
  loop -->|submit_diagnosis| verify[evidence verifier]
  verify --> store
  api -->|GET /incidents| store
```

| Piece | Where | What it shows |
|---|---|---|
| Providers | `agent/src/incident_agent/llm/` | one interface, four implementations over raw REST; rate limiter and retries in `http.py` |
| Diagnosis | `diagnosis.py` | the `submit_diagnosis` schema, built from the topology; readable rejections |
| Verifier | `verifier.py` | does each quote appear in the output it cites? numbers at the precision quoted |
| Tools | `tools.py` | MCP client with retries; what counts as an error and which errors to retry |
| Prompts | `prompts.py` | the system prompt, the `<untrusted-data>` fence, the injection flag, the repair request |
| Loop | `loop.py` | budgets, the forced final turn, one repair, repeated-call guard |
| Grouping | `grouping.py`, `topology.py`, `alerts.py` | repeat, join a related open incident, or start a new one |
| Store, worker, API | `store.py`, `schema.sql`, `worker.py`, `app.py` | Postgres tables, the advisory lock, crash recovery, `/alerts` and `/incidents` |
| Live checks | `scripts/smoke-agent.sh` | a synthetic alert through the real stack; grouping and resolve |
| Make targets | `make up-agent` (now starts the agent), `make test-agent`, `make test-agent-live` | |

## Key concepts

**An agent is a loop, not a framework.** Send the conversation and the tool
list to the model; if it asks for tools, run them and append the results; if
it submits a diagnosis, stop. The loop is about 350 lines of plain Python
(ADR 0011). A framework would hide exactly the parts an interviewer asks
about: what happens on a bad answer, a repeated call, or a budget running out.

**The answer is a tool call too.** The diagnosis is submitted by calling a
pseudo-tool, `submit_diagnosis`, whose JSON Schema is the Pydantic
`Diagnosis` model. The service fields are enums built from `topology.yaml`,
so the model can't name a service that doesn't exist. Using the same native
tool-calling path for the answer means one code path for every provider, and
no free-text JSON to fish out of a reply.

**Budgets, then a forced final turn.** Three limits: 10 model steps, 150,000
tokens and 240 s of wall clock. When one runs out, the model gets a last turn
that offers only `submit_diagnosis`, so it must answer with what it has. A
hard timeout (wall clock + 60 s) stops a provider that hangs. An
investigation that can't produce an answer is recorded as FAILED with its
reason; it is never silently dropped.

**One repair, then fail.** If the model submits something the schema
rejects, or replies with text instead of a tool call, it gets one message
that lists the problems in plain words and asks again. A second failure ends
the investigation. More repairs would mostly spend tokens on a model that has
already lost the thread. The problems are stored, so the evals can count
them.

**Tool output is data, and it is fenced.** Every result is redacted again
(the server already redacted it; this is the second layer), cut to 16,000
characters, and wrapped in `<untrusted-data>` tags. A closing tag inside the
data is defused, so a log line can't end the fence early. The system prompt
says text inside the fence is never an instruction. Text that looks like an
injection ("ignore previous instructions") is flagged and logged, but never
removed: removing it would hide evidence of an attack.

**Evidence is checked by code, not trusted.** Each piece of evidence cites a
`tool_call_id` and quotes 1–5 short strings from that output (ADR 0013). The
verifier checks that the id exists in this investigation and that each quote
appears in the output: as a case- and whitespace-insensitive substring of the
raw text or of any string inside the JSON, and for numbers, at the precision
quoted ("8.8%" matches 0.08765 rounded either way). Confidence is multiplied
by the fraction that verified, and anything unverified sets `needs_human`. In
the first live tests, the verifier caught a quote the model made up, and the
confidence went from 0.8 to 0.

**Grouping before investigating.** Two alerts about the same fault should be
one investigation, not two. A new alert with a fingerprint already in an open
incident is a repeat. Otherwise it joins the most recent open incident from
the last 15 minutes whose services are related in the topology (a dependency
or a shared Kafka topic, in either direction). Otherwise it starts a new
incident. A Postgres advisory lock serialises placement, so two webhooks
arriving together can't both create an incident. An incident resolves when
all its alerts resolve.

**Settle, then investigate.** The worker waits 30 s after an incident opens,
so alerts that fire together land in it before the model looks. One worker
runs one investigation at a time: the client limits itself to 10 model
requests a minute for the free tier, and parallel investigations would only queue on the rate limiter.
On restart, `investigating` incidents are marked failed (their loop died with
the process) and `pending` ones are queued again.

**Providers over raw HTTP.** Gemini, Anthropic and Ollama are each 125–170
lines of request building and response parsing over one `JsonPoster`, which
owns the rate limiter and the retries (408, 429, 5xx, 529; Retry-After or
Google's RetryInfo). No SDK, so no new dependency, one retry policy, and the
whole wire format is visible (ADR 0012). Each model turn keeps the raw
provider turn, because Gemini requires its thought signatures sent back
unchanged. The `fake` provider plays a script, so every test and CI run is
free and deterministic.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Plain loop, no agent framework | ready-made features (memory, planners) | every step visible, testable, defensible |
| Answer through a pseudo-tool | provider-specific structured-output modes | one path for every provider; enums from the topology |
| Raw REST, no provider SDKs | SDK conveniences and typed responses | no new dependencies, one retry policy, visible wire format |
| One repair | answers a second repair might rescue | bounded cost; failures are recorded, not hidden |
| Repeated-call guard | the model re-reading a result on purpose | no loops calling the same tool 8 times |
| Quote-based verification | catching wrong reasoning over true quotes | a cheap, exact check that catches made-up evidence |
| One worker, 30 s settle | parallel investigations, 30 s of latency | free-tier limits respected; related alerts grouped first |
| Grouping by topology and time | grouping by learned similarity | rules you can explain and test |
| Redpanda 768 → 576 MiB | headroom for Redpanda | room for the agent within 3.5 GiB, measured at 148–157 MiB |

## What broke, and what it taught

Each of these came from a test, a lint, a live run or a measurement.

- **The model called the same tool 8 times.** With a longer alert text,
  gemini-3.5-flash-lite called `get_service_topology` again and again. The
  loop was correct; the input changed the model's behaviour. The fix was a
  guardrail: an identical call that already got a `tool_call_id` returns
  "already called" instead of running. A call that failed before reaching
  the tool may still be retried.
- **Two user turns in a row.** The forced final turn and the repair request
  were sent as a second user message after the tool results. Providers
  expect turns to alternate, so the conversation was malformed. `ToolResults` now carries an optional text that each provider
  puts in the same turn.
- **A docstring leaked into the model's schema.** Pydantic turns a class
  docstring into the schema's description, so a note for developers was sent
  to the model. The note became a comment, and the model got a description
  written for it.
- **The redaction test failed for the right reason.** A scripted model typed
  a secret into its arguments. The test was split into the two real
  properties: what the model receives is redacted, and what is stored is
  redacted.
- **Test expectations that were wrong, not the code.** "0.5" does verify
  against 0.4612 (rounding to one place), and notification-service *is*
  related to payment-service (a shared topic). The tests were corrected.
- **mypy caught Pydantic aliases.** Constructing `Alert` with alias keyword
  arguments doesn't type-check; the store now validates a dict instead.
- **Repair reasons were lost.** The first version counted repairs but didn't
  say why. They are now logged and stored (`repair_problems`), because the
  evals need to know what went wrong.
- **gitleaks flagged a fake key** in a test. It is now assembled at runtime,
  so the scanner stays strict.
- **zsh doesn't split `$A up`.** A command stored in a variable ran as one
  word, and a "fake provider" run used Gemini. The scripts run under bash.

## Measured in this phase

From `docs/RESOURCES.md` (Phase 5 section) and the live runs:

- **Tests:** 190 agent tests, 99% line coverage; the whole `make test` passes.
- **Memory:** `core` + `obs` + `agent` under k6 at 2 orders/s with a held
  fault used 1,810–1,898 MiB in total. The agent idles at about 64 MiB and
  reached 76 MiB (`docker stats`) and a cgroup peak of 109 MiB during an
  investigation, under its 128 MiB limit. Redpanda at its new 576 MiB limit
  used 148–157 MiB. No swap, no OOM kills.
- **One live investigation on a held fault** (`provider-errors`, Gemini
  free tier): two alerts grouped into one incident; diagnosis
  payment-provider-sim / external_provider_degraded, which is the scenario's
  ground truth; 3 of 3 evidence items verified; 9 model steps, 8 tool calls,
  about 98,000 tokens, 50 s. This is n = 1. It shows the pieces work
  together; it says nothing about accuracy. Phase 6 measures that.
- **One live run on a synthetic alert:** the model recognised that nothing
  was wrong, but quoted the alert text while citing the topology call. The
  verifier failed that evidence, so the stored confidence was 0 and the
  incident was marked for a human.

## Known gaps

- **Short quotes verify too easily.** A quote of a key name like "state"
  passes as long as it appears in the output. The verifier proves the quotes
  exist, not that they support the conclusion. Phase 6 will show how often
  this matters.
- **Leftover signals can capture an unrelated alert.** Soon after a reverted
  fault, a synthetic alert was confidently blamed on the old fault, because
  the tools' 15-minute windows still held its errors. The Phase 6 runner must
  wait for recovery between scenarios.
- **Grouping rules are hand-written.** Two unrelated faults in related
  services within 15 minutes are merged into one incident.
- **No suggested-actions table yet.** The action is stored as text in the
  diagnosis; Phase 7 adds the approval queue.
- **Phase 6 memory:** all four profiles with k6 would be 3,600 MiB of limits,
  16 MiB over the budget. A fix will be proposed in Phase 6.
- **Free-tier throughput:** the live investigation took 9 model steps, and
  the client allows 10 model requests a minute, so expect about one
  investigation a minute.

## Likely interview questions

**Why didn't you use LangChain or another agent framework?**
The loop is small, and the hard parts are the policies around it: budgets,
repair, repeated calls, untrusted output, evidence checks. Writing them in
plain Python makes each one a few lines I can test and explain. A framework
would add a dependency and hide the parts I need to control.

**How do you stop the agent from running forever?**
Three budgets (steps, tokens, wall clock), a forced final turn that only
allows the answer, a hard timeout above that, and a cap of four tool calls a
turn. Every way out is recorded: diagnosed, or failed with a reason.

**How do you know the diagnosis isn't hallucinated?**
I don't fully. I know its quotes are real: each must appear in the output of
a tool call made in this investigation, and anything unverified lowers the
confidence and sends it to a human. A model can still draw a wrong
conclusion from true quotes. That's what the evals measure, against ground
truth from the fault injector.

**What stops a log line from taking over the agent?**
Layers. Tool output is redacted, fenced, and described to the model as data.
The tools are read-only. The agent can't act: any action goes through human
approval (Phase 7). So the worst an injection can do is mislead a diagnosis,
which the evidence check and a human review make visible. Suspicious text is
flagged in the logs, not removed.

**Why one worker?**
The bottleneck is the model's rate limit, not CPU. Parallel investigations
would wait on the same limiter and use more memory. A queue in Postgres makes
the work survive a restart.

**Why does an incident wait 30 seconds before it's investigated?**
Alerts from one fault rarely arrive together. Waiting lets related alerts
join the incident, so the model sees both symptoms and one investigation
covers them. It's 30 s on top of a 2-minute `for:` in the alert rules.

**How do you test an LLM agent without paying for it?**
A fake provider plays a script of model turns, and fake tools return canned
outputs. That covers every branch of the loop: repairs, budgets, repeated
calls, errors. Each provider's request and response formats are tested
against hand-written examples of its API. Live runs are separate, small and deliberate.

## What would change at 100× scale

- **A real queue and several workers**, with per-provider rate limits shared
  across them, and paid quotas instead of the free tier.
- **Grouping from data**: correlation over past incidents rather than
  hand-written topology rules, and a way for humans to split and merge.
- **Stronger evidence checks**: require quotes to contain the anomalous
  value, or check claims against the time series directly.
- **Caching tool results** across the incidents of one outage, since several
  investigations ask the same questions.
- **Prompt caching** for the long, stable system prompt and tool list,
  which are most of each request's tokens.
