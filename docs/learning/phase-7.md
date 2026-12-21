# Phase 7: console and human-approved remediation, learning notes

## What we built

Fixing an incident is a separate path from diagnosing it, with a person in the
middle. After a diagnosis, code proposes at most two actions. A person sees
the investigation in a React console and approves or rejects each one. A
separate executor on the host runs approved actions, and every step lands in
an append-only audit log (ADR 0017).

```mermaid
flowchart LR
  alert[Alertmanager] --> agent[agent: investigate, diagnose]
  agent -->|code, not the model| propose[propose: unset_flags, restart_service]
  propose --> q[(actions: proposed)]
  q --> console[console: Approve / Reject]
  console -->|X-Faultline-Console header, operator name| api[agent API]
  api --> q2[(actions: approved / rejected)]
  q2 --> exec[executor on the host, as executor_svc]
  exec -->|recheck allowlist, flag values, age| run[write flag file / docker compose restart]
  run --> done[(succeeded / failed)]
  q & q2 & done --> audit[(audit_log, append-only)]
```

| Piece | Where | What it shows |
|---|---|---|
| Proposals | `agent/src/incident_agent/remediation.py` | the allowlist, `check()`, `propose()` from a diagnosis and the flag files |
| Queue and audit | `schema.sql`, `store.py` (`decide`, `expire_stale`) | the state machine, row locks, the append-only trigger |
| Decisions API | `app.py` | `POST /actions/{id}/approve` and `/reject`; the console header, Host check, expiry loop |
| Executor | `executor.py` | claim with `SKIP LOCKED`, recheck, `HostRunner` (flag files, `docker compose restart`), crash recovery |
| Least privilege | `schema.sql` (grants), `infra/postgres/agent-db.sql` | `executor_svc` can read actions and write outcomes, nothing else |
| Console | `console/src/` | list, detail (diagnosis, timeline, actions, audit), evals, Grafana links |
| Live checks | `scripts/smoke-remediation.sh` | propose → refuse forged requests → approve → execute → audit → privileges |
| Make targets | `executor`, `test-remediation-live`, `console`, `test-console` | |

## Key concepts

**The model never chooses an action.** The diagnosis says *what* is wrong:
service and category. Code turns that into an action with a fixed rule:
- flags set on the root-cause service → turn them off;
- resource exhaustion → also restart it;
- anything else (a database, Redpanda, the provider) → nothing.

So nothing the model writes, and nothing a prompt injection in a log line
writes, can reach `docker`. The model's `suggested_action` text is shown as
advice and never parsed.

**Check at every hop, not just the first.** The allowlist is checked three
times: when the action is proposed, when it is stored (a CHECK constraint on
`kind`), and again in the executor just before it runs. The executor doesn't
trust the database row, because anyone with database access could have
written it.

**Approve what you saw.** An `unset_flags` action stores the flag values the
person saw. If the flags changed since (someone else fixed it, a new fault
arrived), the executor refuses and changes nothing. An approval older than
5 minutes, or for an incident that has since resolved, expires instead of
running late.

**Never retry, never run twice.** The executor marks an action `running` in
the same transaction that claims it (`FOR UPDATE SKIP LOCKED`). If it dies
there, the next start marks the action `failed` with "check the system before
acting again". A restart that timed out may still be in progress, so a person
decides whether to try again.

**Append-only audit, enforced by the database.** A trigger refuses UPDATE and
DELETE on `audit_log`, and the audit row is written in the same transaction
as the status change. The executor's role can only INSERT there. The live
check tries to delete the audit log as that role and expects a refusal.

**No login, so the browser is the threat.** Everything binds to 127.0.0.1, but
any web page open in the same browser can send requests to localhost. Three
things stop it:
- **Cross-site requests.** Decisions need an `X-Faultline-Console` header. A
  page on another origin can only send a custom header after a CORS
  preflight, and neither the agent nor Vite (`cors: false`) ever approves
  one.
- **DNS rebinding** (a hostile domain that resolves to 127.0.0.1). The agent
  checks the Host header, and Vite checks it too.
- **Reading files through the dev server.** Vite may serve `console/` and
  `evals/reports/` only, so `.env` is refused.

**Untrusted output stays text.** Tool output can contain anything a log line
contains. React renders it as text, and a test puts `<img onerror=...>` in a
tool output and checks that no element appears.

**Deep links rebuild the agent's query.** The metrics, logs and trace tools
record the exact PromQL, LogQL or TraceQL and the time window they used.
The console builds a Grafana Explore URL from them, so a person sees exactly
what the model saw, over the same window.

## Trade-offs we made

- **Two actions, not three.** Scaling a consumer fixes no scenario here and
  costs a replica's memory. It is deferred, with the reason in ADR 0017.
- **The executor runs on the host.** Restarting a container needs Docker. In a
  container that means the Docker socket, which is root on the host, next to
  services that read untrusted input. On the host it is a plain process that
  can only do two things.
- **Polling, not WebSockets.** Polling every 5 s keeps the API stateless and
  the console small. Decisions refresh the page at once.
- **The operator name is a label.** Anyone who can open the page can approve.
  That's fine on a laptop, and the README and ADR say so.
- **Explore needs a sign-in.** Letting anonymous viewers into Explore would
  have meant loosening Grafana's anonymous role. The links say "sign-in
  needed" instead.

## What broke, and what it taught

- **The first executor test failed with "permission denied".** The test applied
  the schema before the `executor_svc` role existed, so the grants (which are
  applied only if the role exists) were skipped. The role fixture now runs
  first for every executor test. Lesson: a grant that depends on order needs a
  test that runs in the real order.
- **The live check exited 143 after passing.** Its cleanup waited on the
  executor it had just killed and returned the signal's status. Lesson: in a
  shell `trap`, decide which exit codes matter.
- **The reason text listed flags the action didn't include.** With more than
  16 flags, the reason named all of them, but the action only the first 16.
  The cap now applies first.
- **The evals page would have crashed with no reports.** The check
  `loaded?.name === chosen` is true when both are undefined, and the next
  line then read `loaded.report`. TypeScript's strict null checks flagged it.
- **The incident list had no severity**, which the spec asks for. The agent's
  list now returns the most severe alert's.
- **Grafana was OOM-killed** while serving a page, with about 45 MiB of
  headroom at 320 MiB (`docs/RESOURCES.md`). Nothing was changed without
  agreement.

## Measured in this phase

- `make test-remediation-live`: all 10 checks pass on the stack. A real
  restart through the executor's code: "restarted notification-service;
  healthy after 9 s".
- In the browser: the proposal was approved in the console, then
  `make executor` ran it. The audit trail showed proposed, approved,
  started and succeeded.
- The evals page shows the same counts as `EVALS.md` for the newest report
  (16/28 root cause, 22/28 service, 46/74 hallucinated evidence).
- Memory: containers 1,827–1,888 MiB under load, unchanged from Phase 5. On
  the Mac, the console takes about 72 MB and the executor about 47 MB.
- Tests: agent 259 (99% coverage), console 19 (Vitest).

## Known gaps

- No authentication. A shared host would need real login and per-user audit.
- The Grafana links were checked for their URL and the redirect an anonymous
  visitor gets. That Explore runs the query was not checked after signing in.
- The executor stops if Postgres drops its connection; `make executor` starts
  it again.
- Grafana's memory headroom is thin and it has no restart policy.

## Likely interview questions

**How do you stop the AI from doing something destructive?**
It can't do anything. Its tools are read-only. Actions are proposed by code
from a short allowlist, approved by a person, and run by a separate process
whose database role can't approve anything. The executor checks the allowlist
again and refuses if the system changed since the approval.

**Why not let the model propose the fix? It knows more.**
Then model output, and any prompt injection inside a tool result, would be one
click from `docker restart`. A fixed rule covers the two fixes we can do
safely. Everything else stays a human's job, and the model's advice is shown
but never run.

**What happens if the executor crashes mid-restart?**
The action stays `running`. On the next start the executor marks it `failed`
with "check the system before acting again". It doesn't retry: a restart that
timed out may still be happening.

**There's no login. How is that safe?**
It's safe for a laptop, not a shared host. Everything binds to 127.0.0.1. The
real risk is other web pages in the same browser. A custom header that no
cross-site page can send without a preflight (which we never approve) stops
them, and Host checks stop DNS rebinding. The name an operator types is a
label, and the docs say so.

**How would two executors not run the same action?**
`SELECT ... FOR UPDATE SKIP LOCKED` claims the row and marks it `running` in
one transaction. A second executor skips locked rows and never sees it as
approved.

## What would change at 100× scale

- Real identity: SSO for the console, the operator from the token, and two
  people needed for a restart in production.
- The executor would act through the orchestrator's API (Kubernetes) with a
  service account limited to those two verbs, not through `docker compose`.
- Push updates (server-sent events) instead of every console polling.
- Proposals learned from outcomes: which approved actions actually ended the
  incident. They would still go through the same human gate.
