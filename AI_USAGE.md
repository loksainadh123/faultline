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
