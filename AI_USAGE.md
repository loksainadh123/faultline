# AI usage log

Faultline is built with an AI coding assistant (Claude Code). This file is an
honest record of what the AI did, what I reviewed, and what was changed or
caught along the way. The AI writes the "AI's account" part of each entry; **I
write the "My review" part myself.**

## Phase 0: Foundation (2026-12-13)

### AI's account

**What the AI did:** proposed the Phase 0 plan and asked setup questions;
checked my machine (macOS 26.5, Apple Silicon, 8 GB; no Docker; JDK 19;
Python 3.13); looked up current image tags and GitHub Action versions instead
of relying on memory; wrote the Compose file, init scripts, Makefile, smoke
test, CI workflow, ADRs 0001–0002, `docs/RESOURCES.md` and these notes; ran
the stack and tests locally.

**What I decided:** OrbStack with a 5 GB cap; renaming the project folder to
remove a space from the path; approving `uv`, the Maven wrapper and gitleaks;
a private GitHub repo.

**Bugs found in AI-generated code during this phase:**

1. **Postgres accepted any password over loopback.** The first version relied
   on the image's default authentication, which trusts TCP connections from
   127.0.0.1 inside the container. The AI's smoke test ("wrong password is
   rejected") failed and exposed it. Fixed with
   `POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256`, and verified in
   `pg_hba.conf`.
2. **`make up-core` failed intermittently.** `docker compose up --wait`
   treats the one-shot `redpanda-init` container as failed once it exits, even
   with code 0. The first run passed by timing luck and the second failed.
   Fixed by running the job with `docker compose run --rm` before starting the
   long-running services. Verified with three warm runs and one cold start.

3. **The CI secret scan never scanned anything.** `gitleaks-action` scans
   the range `<first pushed commit>^..<last>`. On the first push, the first
   commit is the repository's root and has no parent, so `git log` failed and
   gitleaks reported "scanned ~0 bytes" before failing the job. A local
   full-history scan found no leaks. Fixed by running the pinned gitleaks
   binary over the whole history in CI. Verified in the CI log: 6 commits
   scanned, no leaks found.

**Verified in CI (GitHub Actions):** lint, secret scan and the core smoke test
all pass on `ubuntu-latest`.

### My review

- Reviewed the Compose configuration, Makefile, database initialization scripts and smoke tests.
- Checked how database roles isolate service data, how Kafka listener addresses work and why containers need explicit memory limits.
- Reviewed the fixes for Postgres password authentication, repeated Compose startup and the initial CI secret scan.
- Checked the reported smoke-test results and resource measurements, and distinguished idle memory usage from configured limits.

## Phase 1: Demo shop (2026-12-13)

### AI's account

**What the AI did:** proposed the Phase 1 plan in four slices (1a order-service
and contracts; 1b provider-sim and payment-service; 1c inventory and
notification; 1d load generator, end-to-end check, docs) and stopped for my
review after each one. It wrote the services, tests, Compose entries, CI jobs,
ADRs 0003–0005 and these notes. It ran every suite locally, ran mutation
checks (delete the code behind a guarantee, confirm a test fails, restore it),
checked each slice live in the running stack, and measured memory.

**What I decided:** Spring Boot 4.2 instead of 3.x (ADR 0004); approving
testcontainers for Python, and cramjam (through aiokafka's compression
extras) after the snappy crash below; a checkpoint after every slice; pushing
only after reviewing each slice.

**Bugs found in AI-generated code during this phase:**

1. **Annotation value not a constant (1a).** A Java annotation took a value
   that wasn't a compile-time constant. The compiler caught it.
2. **Test spy found no Kafka template (1a).** Spring Boot registers its
   template as `KafkaTemplate<?, ?>`, so a test that spied on
   `KafkaTemplate<String, String>` found nothing. Fixed by declaring the bean
   with explicit types.
3. **CI stopped running the stack smoke test (1a).** `make test` was redefined
   to run the service suites, so the `smoke-core` job ran the Java tests twice
   and `scripts/smoke-core.sh` not at all, and stayed green. The AI found it while
   re-reading the workflow; fixed in `8d5aa8a`.
4. **Provider-sim could block an idempotency key forever (1b).** If a request
   was cancelled while sleeping (client disconnected), the key stayed "in
   progress" and every retry got 409. Fixed by releasing the key on any
   exception, with a ledger test.
5. **Every HTTP call from payment-service failed (1b).** The JDK `HttpClient`
   tries an h2c upgrade on plain `http://`, and uvicorn and WireMock drop the
   connection. Fixed by pinning HTTP/1.1.
6. **Failed retries were invisible (1b).** Spring only logged "Seeking to
   offset", which would hide a stuck payment from on-call. Added a retry
   listener that logs every failed attempt and each dead-letter.
7. **Tests depended on earlier runs (1b).** With reused Testcontainers,
   uncommitted messages from earlier JVMs were redelivered and advanced the
   WireMock scenarios, and leftover outbox rows filled a relay batch. Fixed
   with a consumer group per run and a contract test that relays until its own
   row is published.
8. **payment-service ran at 83% of its memory limit (1b).** Measured, then the
   limit was raised from 384 to 448 MiB.
9. **CI action tag didn't exist (1b).** `astral-sh/setup-uv@v10` has no
   floating major tag. Pinned an exact release (`a83350e`).
10. **The race test wasn't concurrent (1c).** The connection pool grew lazily,
    so the 10 requests mostly took turns (1 conflict instead of 9). The test
    pool now opens every connection up front, and the test asserts conflicts
    happened. The AI's first check of this (a log count) was also wrong; the
    caplog assertion is what verified it.
11. **Consumers crashed on compressed batches (1c).** An old `rpk`-produced
    message was snappy-compressed and aiokafka had no codec. Fixed with the
    compression extras, plus a test per codec.
12. **A crashed consumer died silently (1c).** The HTTP server stayed healthy
    while nothing was processed. Now logged at CRITICAL, and both health
    endpoints report DOWN.
13. **Wrong expected value in a test (1c).** A notification test assumed the
    example `PaymentFailed` reason was `CARD_DECLINED`; it is `OUT_OF_STOCK`.
    Fixed the test, not the example.

**Verified in CI (GitHub Actions):** lint, secret scan, one job per service
suite, and the core smoke test all pass on `ubuntu-latest`.

### My review

- Traced the order flow through payment, inventory and notification processing.
- Reviewed how the outbox keeps the order and event record in one transaction, while consumers handle possible duplicate delivery.
- Checked payment idempotency, inventory version checks, retry limits, circuit-breaker behaviour and poison-message handling.
- Reviewed unit, integration and contract tests, focusing on failures and concurrency as well as successful requests.

## Phase 2: Observability (2026-12-13 to 2026-12-14)

### AI's account

**What the AI did:** proposed the Phase 2 plan in four slices (2a instrument
the services; 2b collector, Prometheus, Loki, Tempo, Grafana and dashboards;
2c alerts, Alertmanager, deploy log, CI; 2d measurements and docs) and stopped
for my review after each. It wrote the instrumentation and its tests, the
collector, Prometheus, Loki, Tempo, Alertmanager and Grafana configs, the
three dashboards, six alert rules with promtool tests, `deploy.sh`, the smoke
scripts, CI jobs, ADR 0006 and these notes. It ran mutation checks on the
infrastructure too (remove the code behind a guarantee or break a config,
confirm a test fails, restore), and measured memory under load four times.

**What I decided:** the Spring Boot OpenTelemetry starter instead of the Java
agent, pull metrics, logs from Docker's files, 100% sampling (ADR 0006);
approving the OpenTelemetry, Micrometer and Prometheus libraries and the six
images; pushing only after reviewing each slice.

**Bugs found in AI-generated code during this phase:**

1. **Wrong trace flags in a test (2a).** A test expected `traceparent` flags
   `01`; OpenTelemetry sends `03` (sampled plus W3C level 2 "random trace
   ID"). The test now accepts any flags and checks the trace ID.
2. **Test read timeout too short (2a).** The first call in the full
   payment-service suite took just over 500 ms under load. Raised to 1 s.
3. **The Python sampler never matched (2a).** It filtered on database
   attributes, but the psycopg instrumentation sets them after the sampler
   runs. It now drops root CLIENT spans instead.
4. **Memory gauge counted page cache (2a).** `memory.current` showed a healthy
   JVM at 97% of its limit. All four services now report the working set,
   like `docker stats`.
5. **Tests assumed a label order (2a).** prometheus_client sorts labels
   differently than the test expected. Tests now parse the exposition format.
6. **Java traced its own health checks and scrapes (2b).** About 20 junk
   traces a minute. Fixed with an `ObservationPredicate`; removing it brought
   11 such traces back in a live run.
7. **Long log lines arrived in pieces (2b).** Docker splits lines over 16 KiB
   and the collector's `container` parser doesn't join them. Added a
   `recombine` step, tested with a 20 KB line.
8. **A smoke check counted old traces (2b).** Tempo's search time range
   selects whole blocks, so "no health-check traces since startup" saw traces
   from before a rebuild. The script now compares each trace's start time.
9. **Exemplar check was flaky (2b).** Exemplars are sampled, so a specific
   request may have none. The check now follows the latest exemplar.
10. **Edited configs didn't take effect (2c).** Prometheus kept its old
    config (no alert rules), because Compose doesn't restart a container when
    a bind-mounted file changes. `make up-obs` now restarts the obs services.
11. **An alert test passed with the rule broken (2c).** Not counting the
    Python consumers' `invalid` outcome still passed the tests. Tests were
    strengthened until that mutation and a 4% threshold both failed them.
12. **Deploy test counted rows from the previous run (2c).** It compared
    against a start time in whole seconds; two quick runs overlapped. It now
    compares row ids.
13. **Loki silently dropped every log in CI (2c).** The images filled the
    runner's disk past 90%, where Loki's WAL rejects writes with HTTP 503.
    Fixed by freeing disk in the CI job (`f905295`).
14. **Grafana lived at its memory limit (2b, 2d).** First raised from 192m to
    256m, then measured hitting 256m thousands of times. The AI's first two
    fixes, `GOMEMLIMIT` and disabling unused plugins, changed nothing when
    measured and were reverted; the limit went to 320m.

**A process slip:** while checking the Compose config, the AI printed the
resolved config to its own command output, which included the local Grafana
admin password from `.env`. Nothing was committed; the password is local-only
(127.0.0.1) and can be rotated.

**Verified in CI (GitHub Actions):** lint, secret scan, one job per service
suite, promtool alert tests, and the full stack smoke test (`core` + `obs`,
including alert delivery and the deploy log) pass on `ubuntu-latest`.

### My review

- Reviewed how trace IDs connect requests, structured logs and distributed traces.
- Checked dashboard queries and alert rules against the signals each failure should produce.
- Examined the alert delivery path and the difference between service liveness and readiness.
- Reviewed telemetry retention and measured resource usage against the laptop’s memory budget.

## Phase 3: Fault injection (2026-12-14)

### AI's account

**What the AI did:** proposed the Phase 3 plan in four slices (3a Toxiproxy
and runtime flags; 3b the chaos CLI and four scenarios; 3c planted bugs and
ten more scenarios; 3d live runs, memory budget and docs) and stopped for my
review after each. It wrote the `chaos/` package and its tests, the 14
scenario files, the planted bugs and their tests in all four services, the
chaos smoke test, `deploy.sh --flag`, the Make targets, the CI steps,
ADRs 0007 and 0008 and these notes. It ran every scenario live and read the
run records, logs and deploy rows to confirm that each fault did what its
ground truth says.

**What I decided:** Toxiproxy only in chaos mode, flags as files, the CLI on
the host and 14 scenarios (ADR 0007); approving PyYAML, pydantic, httpx and
the Toxiproxy image; counting a 409 "in progress" answer as a circuit breaker
failure; turning off swap for every container (ADR 0008); shrinking k6 and
Redis to fit the budget during chaos runs; `GOMEMLIMIT` for Tempo after it was
OOM-killed; defining memory pressure as "near the limit and still climbing";
closing other apps during live runs; pushing only after reviewing each
slice.

**Bugs found in AI-generated code during this phase:**

1. **Restarting Toxiproxy broke Redis (3a).** `make up-chaos` restarted
   Toxiproxy, which came back with a new IP, and payment-service's Redis
   client kept using the old one. Proxies are now reloaded through the API.
2. **A smoke check passed for the wrong reason (3a).** "Cutting Redis makes
   payment not ready" passed because payment was already not ready (bug 1).
   Each check now requires the service to be ready before the cut.
3. **A smoke check assumed a 503 (3a).** order-service's readiness endpoint
   doesn't answer at all with its database cut. Not ready now means no 200
   within 3 s.
4. **Logging set up after the app was built (3a, Phase 1 code).** Lines
   logged while the Python apps were built were dropped.
5. **The load generator couldn't start in chaos mode (3b).** It was started
   with the chaos Compose file but without the chaos profile, and Compose
   refused: "depends on undefined service toxiproxy".
6. **Warm-up looked like a fault (3b).** A cold service's first slow requests
   fell inside the scenario window. Runs now wait for 60 s with every signal
   and alert clear.
7. **The shop sold out under load (3b, Phase 1 code).** 1,000 units per SKU
   lasted about 20 minutes and hid provider faults. Seed is now a million.
8. **The circuit breaker couldn't see a slow provider (3b, Phase 1 code).**
   409 "in progress" answers counted as successes; the breaker never opened.
9. **A consumer died after the laptop slept (3b, Phase 1 code).**
   `CommitFailedError` after a rebalance ended the consumer task. It is now
   logged and consumption goes on.
10. **A run died on one failed HTTP probe (3b).** After the laptop slept, a
    timeout aborted the run with no record. A failed probe is now retried.
11. **The memory limits weren't limits (3c).** The budget assumed a container
    over its limit is OOM-killed, but Docker allows as much swap again by
    default, so the memory-leak scenario never ended in a kill. Swap is now
    off for every container (ADR 0008).
12. **A red-herring scenario whose noise couldn't happen (3c).** It paired
    inventory warnings with a Redis outage, which stops every payment before
    it reaches inventory. The run passed; reading the logs showed zero
    warnings. The real fault is now a slow orders database.
13. **No headroom for Tempo once swap was off (3d).** The AI turned swap off
    after measuring steady load only. Tempo was OOM-killed six minutes into
    the first full scenario run and stayed down; nothing alerted, because the
    observability containers aren't scraped. Fixed with `GOMEMLIMIT`.
14. **A recommended threshold that fired on a healthy service (3d).** The
    AI recommended lowering the memory check from 90% to 80% without checking
    the services at rest. payment-service's JVM sits flat at 84%, so every
    run refused to start, which cost a 20-minute rerun. The check now also
    requires growth, with promtool tests for both cases.
15. **An existing test file overwritten (3d).** While adding a test, the AI
    wrote `chaos/tests/test_signals.py` without reading it first and deleted
    its two tests. The test count (61 instead of 63) gave it away; the file
    was restored from git and the new test appended.

**Unsupported claims caught before they were committed:** a commit message
called the two CI scenarios "the fastest" (the live runs didn't support it);
two draft sentences in ADR 0007 overstated what the tests and runs had shown;
a draft of these notes blamed slow recoveries on latency checks when the
cause is the alerts' 5-minute windows. All were corrected against the run
records and metrics.

**An environment finding:** the first full run was corrupted by the laptop,
not the code. macOS was swapping the Docker VM (8.6 of 10 GB swap in use,
1.6 GiB moved per minute), which paused both JVMs for 1–3 s. The AI found it
by ruling out the heap (52 MiB in use) and reading `vm_stat`; the reruns
passed with other apps closed (`docs/RESOURCES.md`).

**Verified in CI (GitHub Actions):** lint, secret scan, every service suite,
the chaos CLI's tests, promtool alert tests, and the full stack smoke test in
chaos mode, including two live scenarios (`redis-down`, `provider-errors`),
pass on `ubuntu-latest`.

### My review

- Reviewed scenario definitions, ground-truth labels, injection steps and recovery checks.
- Checked how automatic cleanup restores the system after successful, failed and interrupted runs.
- Examined cascading failures and red herrings to distinguish the initiating fault from secondary symptoms.
- Reviewed the safeguards that bound resource faults and keep fault-control access separate from investigation tools.

## Phase 4: MCP tool server (2026-12-14)

### AI's account

**What the AI did:** proposed Phase 4 in four slices and stopped for my
review after each:
- 4a: the tool framework, topology, metric templates, Kafka lag and the HTTP
  server;
- 4b: logs, traces and deploys, and the read-only database role;
- 4c: runbooks, embeddings and search;
- 4d: measurements and docs.

It wrote the `mcp-observability/` package and its 225 tests, the ten
runbooks, the database role scripts, the indexer job and the live smoke
test. It also wrote the Make targets, the CI steps, ADRs 0009 and 0010 and
these notes. It called every tool against the live stack and measured the
container's memory, the indexer's and the retrieval quality.

**What I decided:**
- approving the `mcp` SDK and `pytest-cov`;
- named metric templates instead of raw PromQL (ADR 0009);
- Gemini embeddings with a hashing fallback (ADR 0010);
- serving MCP over HTTP from its own container;
- generating the two database passwords into `.env` without showing them;
- keeping the server at 96 MiB and capping concurrency, instead of raising
  the limit;
- fixing the consumer counters in their own commit;
- pushing only after reviewing each slice.

**Bugs found in AI-generated code during this phase:**

1. **"No errors" read as "no data" (4a).** With nothing failing there was
   no failure series, so the error-ratio templates returned nothing. The
   unit tests' fake Prometheus didn't show it; the live run did. A missing
   part now counts as 0.
2. **An error result the client couldn't parse (4a).** The hand-built
   result for an unknown argument lacked a field the protocol requires, and
   the client crashed. Results are now built from the SDK's types.
3. **A redaction test that passed for the wrong reason (4a).** A mutation
   check (break each of five safeguards, see whether a test fails) found
   that the card test's sample timestamps were themselves valid card
   numbers. Fixed; all five mutations are now caught.
4. **A test helper that called itself (4a).** A regex edit rewrote the
   helper's body into a call to itself; the test run caught it.
5. **Credential-shaped test data failed CI (4a).** Gitleaks flagged a fake
   AWS key and private-key headers in the redaction tests (run
   49395299972). The values are now built at runtime. The AI advised
   against rewriting history, since they were never real.
6. **The smoke test started too few Compose profiles (4b).** The MCP
   server depends on services in `obs`, and later in `core`. The live run
   failed until the helper used all three.
7. **A missing password would have exited 0 (4b).** psql's `\quit` exits
   with success, so the role script would have "succeeded" without a
   password. It raises an error now.
8. **A level filter that silently hid infrastructure logs (4b).** A live
   probe showed Loki gives most postgres, redis and redpanda lines an
   unknown level. The code was right, but the agent wasn't told; the tool
   description now says so.
9. **An invalid check reported nothing true (4b).** In zsh, `$C stop`
   didn't split into words, so a check that was meant to stop the provider
   never ran (exit 127), and its query used the wrong label. The result
   was discarded and the check redone as a bash script.
10. **The indexer loaded the MCP SDK for nothing (4c).** It measured 81 of
    its 96 MiB, 32 of them for the SDK, pulled in by one exception class.
    That class moved to its own module, and the indexer is now at
    54–62 MiB, with a test that it doesn't import the SDK.
11. **A test helper mixed two kinds of waiting (4c).** The rate limiter and
    the retry loop shared one sleep recorder, so a test's retry delays
    included the limiter's waits.
12. **The commit script broke what it committed (4c).** Splitting 4c into
    commits by script dropped a file's exec bit. It also printed OK whether
    or not the tests passed. Testing each commit in its own worktree then
    found an unsorted import, a missing newline and an import from the
    wrong module. The script also read a moving `HEAD`. All of it was
    fixed before the push.
13. **The first failure after a restart was invisible (4c, Phase 1 code).**
    Found when `consumer_error_ratio` had no data after a redeploy:
    prometheus_client creates a labelled series at its first use, so the
    first error starts at 1 and has no rate. The consumer counters now start
    at 0. HTTP status series have the same gap and can't be pre-created; it
    is documented.
14. **A burst reached the memory limit (4c).** Eight concurrent large calls
    took the server's cgroup to 96 of 96 MiB without an OOM kill. The
    server now serves at most three calls at once and answers 503 beyond
    that.

**Unsupported claims caught before they were committed:**
- A runbook said payment-service logs circuit breaker state changes. The
  code doesn't, so the claim was removed. The runbook now names the reasons
  failed payments are actually logged with, checked against the code.
- Drafts of ADR 0009, ADR 0010 and these notes contained four more:
  - a wrong reason why the concurrency cap allows three calls;
  - the share of search latency spent embedding;
  - the size of two alternatives that were never tried;
  - how PromQL could fix the first-use gap.

  All four were removed or reworded before the commit.
- The hashing fallback's ranking was not tuned to the AI's own test
  questions. The assertion on it was removed, and the live check reports
  the scores instead.

**Verified in CI (GitHub Actions):** lint, secret scan, every service suite,
the MCP server's tests at 100% coverage, and the full stack smoke test.
The smoke test includes every MCP tool, the database roles, the concurrency
cap and runbook search with the hashing embedder (no API key in CI). It all
passes on `ubuntu-latest` (run 49428090397).

### My review

- Reviewed input validation, query allowlists, timeouts and result-size limits for each tool.
- Checked that investigation tools use read-only access and assign identifiers to recorded tool calls.
- Traced runbook retrieval through embeddings and pgvector, including fallback behaviour.
- Reviewed tests for invalid inputs, unavailable dependencies and attempts to bypass query restrictions.

## Phase 5: incident agent (2026-12-15)

### AI's account

**What the AI did:** proposed Phase 5 in four slices:
- 5a: the LLM providers behind one interface;
- 5b: the diagnosis schema, the evidence verifier and the MCP client;
- 5c: the investigation loop, alert grouping, the store, the worker and the
  API;
- 5d: Compose, the memory budget, CI, measurements and docs.

It wrote the `agent/` package and its 190 tests (99% line coverage), the
agent's database role script, the Compose service, the live smoke test, the
Make targets, the CI step, ADRs 0011–0013 and these notes. It ran the agent
live against Gemini: first with canned tool outputs, then on the real stack
with a synthetic alert and with a held `provider-errors` fault. It measured
memory for the whole `core` + `obs` + `agent` stack under load.

**What I decided:** I started the phase and then told the AI to go ahead
with its recommended option at each decision while I was away, and to
complete as much as possible. So these were the AI's recommendations,
applied without my review at the time:
- a plain Python loop over native tool calling, with the answer submitted
  through a `submit_diagnosis` pseudo-tool (ADR 0011);
- raw REST over httpx for every provider, so no provider SDK was added as a
  dependency (ADR 0012);
- quote-based evidence verification that scales confidence by the verified
  fraction (ADR 0013);
- one repair, a repeated-call guard, and budgets of 10 steps, 150,000
  tokens and 240 s;
- grouping by fingerprint, topology and a 15-minute window; one worker with
  a 30 s settle delay;
- **lowering Redpanda from 768 to 576 MiB** to fit the agent inside the
  3.5 GiB budget. CLAUDE.md says a budget fix is agreed before it changes,
  so this one needs my explicit confirmation; it is in its own commit
  (d50b371) and easy to revert;
- generating the agent's database password into `.env` without showing it;
- committing locally and not pushing until I've reviewed.

**Bugs found in AI-generated code during this phase:**

1. **The model called the same tool 8 times (5c, live).** With a longer
   alert text, gemini-3.5-flash-lite repeated `get_service_topology`. The
   loop was correct; the model's behaviour changed with the input. An
   identical call that already returned now gets "already called" instead
   of running again.
2. **Two user turns in a row (5c).** The final-turn and repair messages were
   sent as a separate user message after the tool results. They now travel
   in the same turn as the results, for every provider.
3. **A developer note leaked into the model's schema (5b).** Pydantic sends
   a class docstring as the schema description. The note became a comment.
4. **A redaction test that tested the wrong thing (5c).** The scripted model
   typed a secret into its own arguments. The test now checks the two real
   properties: what the model receives and what is stored are redacted.
5. **Wrong test expectations (5b, 5c).** "0.5" does match 0.4612 at one
   decimal place, and notification-service is related to payment-service
   through a shared topic. The expectations were fixed, not the code.
6. **Dead code in the number parser (5b).** An `except` branch could never
   run; coverage showed it. It was removed, and NaN and Infinity outputs got
   their own test.
7. **Type errors mypy caught (5c).** Pydantic alias keyword arguments and a
   provider model name that could be `None`. Fixed at the source.
8. **Repair reasons were not recorded (5c).** Only a count was stored. The
   problems are now logged and stored for the evals.
9. **A fake key in a test failed gitleaks (5a).** It is built at runtime.
10. **A gitleaks command scanned the whole disk.** Given several paths, it
    ignored them. It is now run once per directory.
11. **A "fake provider" live run actually used Gemini (5d).** In zsh, a
    command stored in a variable didn't split into words, so the
    environment override never applied. The run was discarded and redone
    under bash.
12. **Compose rejected the agent profile on its own (5d).** The agent
    depends on Postgres from `core`. The scripts start all three profiles.

**Unsupported claims caught before they were committed:**
- Drafts of these notes said the loop was about 300 lines (it is 355), that
  each provider was about 150 lines (125–170), that "some providers reject"
  two user turns in a row (not tested; reworded to what was actually
  wrong), and that the provider tests use recorded API responses (they use
  hand-written examples).
- The live investigation that found the right root cause is reported as one
  run (n = 1), not as accuracy.

**Verified in CI (GitHub Actions):** not yet. Nothing from this phase is
pushed. The CI workflow now runs the agent's tests and a live smoke test
with the fake provider; both pass locally (`make test`, `make lint`,
`make test-agent-live` with `LLM_PROVIDER=fake`).

### My review

- Traced alert grouping, provider selection, tool execution and structured diagnosis validation.
- Reviewed rate limiting, retry backoff and the step, token and time budgets that bound an investigation.
- Checked redaction, untrusted tool-output handling, invalid-output repair and evidence verification.
- Examined safe failure paths and confirmed that diagnosis generation and remediation approval have separate responsibilities.

## Phase 6: evaluation harness (2026-12-15 to 2026-12-20)

### AI's account

**What the AI did:** proposed Phase 6 in four slices:
- 6a: variants, fixtures, replay and scoring, tested with the fake model;
- 6b: live recording inside the chaos runner, and the first recorded incident;
- 6c: the live batch, all 14 scenarios twice;
- 6d: replay of V0–V3, agent fixes, the after-fix replay, docs.

It wrote the `evals/` package (74 tests, 100% coverage), the `hold` hook in
the chaos runner, the Make targets, the CI smoke replay, ADRs 0014–0016,
`EVALS.md` (generated) and these notes. It ran the 5-hour live batch, two
full replays and the after-fix replay, and measured memory for `up-eval`.
Part of 6d (the baseline replay, computed runbook searches and ADR 0015) ran
in a second session forked from this one. That session stopped on an access
error, and this one finished the slice.

**What I decided:**
- started each slice and approved each plan ("go");
- after the memory-leak run timed out, told the AI to restart the stack and
  rerun it;
- kept the replays on the free tier rather than paying for Gemini to finish
  them sooner;
- approved the 6d fix plan: change the loop's mechanics, not the prompt
  (ADR 0016);
- approved each push.

**Bugs found in AI-generated code or setup during this phase:**

1. **The gitleaks allowlist hid real secrets (6b).** Limiting the
   `key=<uuid>` exception to `evals/fixtures/` made gitleaks 8.30.1 skip
   every file there. Planted fake keys showed it. The path clause was
   removed; the exception is the regex alone.
2. **A chunk-cut UUID failed the secret scan (6c).** gitleaks reads large
   files in chunks. The regex also allows the start of a UUID now, and the
   planted keys are still caught.
3. **The batch script stopped on the last scenario (6c).** It read make's
   exit code 2 as a stop signal. Memory-leak was last anyway, and was rerun
   after a stack restart.
4. **A grammar slip in a chaos error (6c):** "no a healthy baseline".
5. **Replay misses distorted the comparison (6d).** V3 scored 8/28 replayed
   against 15/28 live, because most of its runbook searches weren't in the
   recording. Fixed by recomputing them (ADR 0015).
6. **A network drop would have paused the replay for a day (6d).** The
   resume script now tells a connection error from a spent quota.
7. **EVALS.md merged two agent versions (6d).** Replay reports from
   different commits were averaged into one section. Each commit now gets
   its own.
8. **Lint and type errors in the 6d fixes:** an unchecked `zip()` (ruff
   B905, the code was simplified instead) and two test scripts mypy read as
   the wrong list type.

**Unsupported claims caught before they were committed:**
- A draft of the learning notes said a full replay took "about 2.5 days"
  (an estimate made before it ran). The report files show about 41 hours,
  and that went in instead.
- A draft said V1's and V2's intervals "barely overlap". They overlap
  between 42% and 51%, and the notes say so.
- The memory figures for Phase 6 are a fresh measurement. The raw samples
  from the live batch were deleted with the scratch files, so only the peak
  total and the eight largest containers from that batch are quoted.

**Verified in CI (GitHub Actions):** the commits up to `11a9dcf` passed
(run 50681833164), including the fake-model replay of all 28 fixtures. The
commits after it are not pushed yet.

### My review

- Reviewed the live-run lifecycle, including healthy-state checks, fault injection, recording, revert and recovery.
- Checked how replay uses recorded tool results and identified where it differs from investigating a changing live system.
- Reviewed metric calculations, variant comparisons and the treatment of failed or incomplete runs.
- Checked that reported results come from recorded measurements and that incorrect diagnoses and unsupported evidence remain visible.

## Phase 7: console and human-approved remediation (2026-12-20)

### AI's account

**What the AI did:** proposed Phase 7 in four slices:
- 7a: proposals from a diagnosis, the approval queue, the audit log;
- 7b: the `executor_svc` role and the host-side executor;
- 7c: the React console;
- 7d: Grafana deep links, ADR 0017, docs.

It wrote `remediation.py`, the queue and audit tables, the decisions API, the
executor and its role, the console (19 Vitest tests), the live check
`smoke-remediation.sh`, ADR 0017 and these notes. It measured memory with the
console and the executor running. In the browser, it approved a proposal in
the console and let the executor run it.

**What I decided:**
- approved the plan: code proposes, not the model; the executor on the host;
  no login, with header and Host checks; scale consumer deferred;
- approved the console's dependencies (React, Vite, Vitest, ESLint and their
  plugins);
- approved each push.

**Bugs found in AI-generated code or setup during this phase:**

1. **The reason text listed more flags than the action held (7a).** Past the
   16-flag cap, the reason named every flag. The cap is now applied first.
2. **The executor's grants were skipped in tests (7b).** The schema was applied
   before the role existed, and the grants apply only if it does. The role
   fixture now runs first.
3. **The live check exited 143 after passing (7b).** Its cleanup waited on the
   executor it had killed. The trap now ignores that status.
4. **A test patched `time.sleep` for the whole process (7b).** `main()` now
   takes the sleep function as a parameter.
5. **The evals page would have crashed with no reports (7c).** An
   `undefined === undefined` comparison passed. TypeScript flagged it.
6. **The incident list had no severity (7c)**, which the spec asks for.
7. **The console said "Unverified evidence" where EVALS.md says
   "Hallucinated evidence" (7c).** The console now uses the EVALS.md term.
8. **Lint and type errors:** exception names (ruff N818), a long line, a
   mypy list-variance error, non-null assertions, and `process` in the Vite
   config.

**Unsupported claims caught before they were committed:**
- The first host memory figures came from `ps` RSS: 4–23 MB. macOS had
  compressed most of the pages under swap pressure. `footprint` gives
  47–72 MB, and those figures went in.
- Grafana's OOM kill could have been blamed on the Explore links. A second try
  with sampling showed a peak of 285 MiB, no kill, and no query run (anonymous
  viewers are redirected). The notes describe it as thin headroom, not as
  Explore's cost.
- The Grafana links are checked for their URL, not for Explore running the
  query after a sign-in. The notes say so.

**Verified in CI (GitHub Actions):** the 7b push (`ef8f122`) failed in
`smoke-stack`. The new remediation check passed there, but the later chaos step
`provider-errors` found no healthy baseline in 300 s (inventory-service p99
latency still high after `redis-down`). The 7c push (`39d0ce0`, run
50723727193) passed every job, including the new console job and the same
chaos step, with no change to the chaos path in between. So the failure was a
slow recovery on the CI runner, not a bug; it can happen again. The 7d commits
are not pushed yet.

### My review

- Reviewed incident pages, investigation timelines, evidence links and suggested-action presentation.
- Checked approval and rejection flows, including repeated submissions and invalid state transitions.
- Reviewed server-side approval checks, executor allowlists and action audit records.
- Examined accessibility, loading states and error handling so investigation failures are understandable in the UI.

## Phase 8: security pass, README and demo (2026-12-21)

### AI's account

**What the AI did:** proposed Phase 8 in four slices:
- 8a: security pass;
- 8b: README and demo;
- 8c: no deploy, recorded in an ADR;
- 8d: close.

It wrote:
- `make audit` and `scripts/maven-sbom.py`, and the CI `audit` job;
- the lz4-java and snappy-java pins;
- the `x-hardened` Compose anchor, the Temurin bump and Grafana's restart
  policy;
- the action pins;
- `docs/SECURITY.md`, `make up` and `make eval`, the README rewrite,
  `docs/DEMO.md`, ADR 0018 and these notes.

It ran the CI smoke sequence on the hardened stack and scanned the built
images. It rehearsed the demo once with Gemini, approving the proposed action
in the console itself, then measured memory again.

**What I decided:**
- approved the plan;
- approved OSV-Scanner (Docker image) as a new tool;
- chose no cloud deploy;
- Grafana gets a restart policy, not a higher limit;
- Explore stays behind the Grafana sign-in;
- the executor is restarted by hand if Postgres drops it.

**Bugs found in AI-generated code or setup during this phase:**

1. **The console crashed on any diagnosis with a second guess (8b).** It typed
   `alternative` as a string; the agent sends `{service, category}`. Found in
   the demo rehearsal, not by the 19 console tests, whose fixture had no
   second guess. Fixed with a test that has one.
2. **The first dependency scan missed most Java jars (8a).** OSV resolved 17
   of 113 from the pom. The SBOM step fixed it, and an image scan confirmed
   it.
3. **One OSV run with both `-r` and `-L` failed (8a).** It is now two runs.
4. **A first draft of `make audit-images` deleted a scratch file with `rm`,
   which the session's safety check blocks.** The target was dropped rather
   than worked around.
5. **The README draft had wrong figures, caught before commit (8b):**
   - memory converted to GiB wrongly (1.83–1.89 instead of 1.78–1.84);
   - "about 400" model calls for `make eval`, which was a guess;
   - 857 calls, which counted repairs twice.

   The README now gives the measured MiB and 805 calls, counted from the last
   full replay report.

**Unsupported claims caught before they were committed:**
- The demo script first said `chaos revert` prints "nothing active". The code
  prints only `reverted`, so the script now says that.
- The ADR's statement about the other clouds' free VMs (about 1 GB) and
  Oracle's card check comes from the providers' general free-tier terms. It
  was not checked against their pages this session.

**Verified in CI (GitHub Actions):** the Phase 8 push (`cfc3287`, run
50816438226) passed all 15 jobs. It was the first run with every action
pinned to a commit and with the new `audit` job, which scanned the lockfiles
and the Java runtime jars (113 and 144 packages) and found no known
vulnerability. `smoke-stack` passed on the hardened containers in 18 minutes.

### My review

- Reviewed the quickstart, architecture documentation, ADRs and demonstration instructions for consistency.
- Checked README claims and evaluation summaries against the underlying reports and measurements.
- Reviewed secret handling, dependency findings, deployment permissions and local resource requirements.
- Updated my understanding of the project’s limitations and the changes needed for higher traffic, stronger availability and production operation.


## Demo GIF completion — 2026-12-21

Codex followed `docs/DEMO.md`, started the local stack and low-rate load,
injected `bad-deploy-npe`, and captured the real console and Grafana pages.
The owner approved Gemini data transfers and installation of FFmpeg and a
temporary Playwright recording tool; neither recording tool was added as a
project dependency. Browser frames were sampled at 2 fps, edited to remove
waits and failed shots, and converted to the README GIF.

Afterwards, Claude Code reworded the injection caption, because the frame
shows lag still at 0 and an old DLQ count. It redrew only that caption bar
(frames 28–47) with Pillow from a scratch script, not a project dependency. It
then checked that every other frame is pixel-identical and that the frame
count and the 120 s length are unchanged.

The owner separately approved the concrete flag-removal proposal before Codex
entered that decision in the console. The executor succeeded and Kafka lag
returned to zero. The GIF preserves the wrong first category and confidence
reduction to 33%; no diagnosis or evaluation figures were fabricated. A
truncated log result lacked an Explore link, so another recorded query is
shown and explicitly labelled. Grafana restarted during capture.

Validation: checked the actual action audit, recovery metrics, GIF dimensions,
frame count and duration, and the README's local image link. Application code
was unchanged; the application test suites were not rerun for this media and
documentation update.

### My review

- The GIF preserves the model's mistake: it names payment-service correctly but chooses poison_message first, with bad_deploy as its second guess. Only one of three evidence quotes verifies, lowering confidence from 100% to 33%.
- The corrected injection caption makes clear that lag is still zero in that shot and the 725 retained DLQ records belong to earlier runs; the final dashboard shows the payment backlog returning to zero.
- I approved disabling new_receipt_format before the decision was entered in the console. The recording shows the approval, executor result and audit trail as separate steps.
- The verified log output is truncated, so its Explore link is unavailable; the recording explicitly labels the alternative Grafana query rather than presenting it as the same evidence.
- Captions explain the cuts and make the silent recording understandable. Dense tool output and audit details are easier to read with the GIF opened at full size; the investigation also visibly reaches its step budget and repairs its answer once.

## Before going public: commit emails rewritten (2026-12-23)

Before the repository was made public, Claude Code found that every commit
carried the owner's personal email as author and committer. At the owner's
request it rewrote all 167 commits with `git filter-branch --env-filter` to
use the owner's GitHub noreply address, after saving a full `git bundle`
backup outside the repository. It then compared the old and new histories
(tree, author name, dates and message of every commit) and found them
byte-identical apart from the email. Because every commit ID changed and
earlier files cite old IDs, it added `docs/COMMIT_IDS.md`, mapping each old ID
to its new one, instead of editing recorded eval data. The rewritten `main`
was force-pushed, and the repository was then made public.
