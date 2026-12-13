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

_To fill in: which files I read line by line, what I questioned or changed,
anything I didn't understand at first and how I resolved it._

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

_To fill in: which files I read line by line, what I questioned or changed,
anything I didn't understand at first and how I resolved it._
