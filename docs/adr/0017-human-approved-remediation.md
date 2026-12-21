# 0017. Remediation: code proposes, a human approves, a host executor runs it

- Status: Accepted
- Date: 2026-12-20

## Context

The agent diagnoses incidents with read-only tools. The spec asks for remediation
that is never automatic: suggested actions wait in an approval queue, a separate
executor runs only allowlisted actions after a human approves in the UI, and every
step is written to an audit log. The spec names three actions: restart a container,
turn a feature flag back off, and scale a consumer.

Whatever runs actions has to reach Docker and the flag files. Docker access is root
on the host in practice. A component that reads model output must not have it.

## Decision

- **Code proposes, not the model.** After a diagnosis, `remediation.propose` turns
  it into at most two actions. It proposes `unset_flags` when the root-cause service
  has flags set, and adds `restart_service` when the category is
  `resource_exhaustion`. It proposes nothing for anything but the four app
  services. The model's answer schema and prompt are unchanged, so the Phase 6 eval
  numbers still describe the deployed agent. The diagnosis's free-text
  `suggested_action` is shown as advice and never run.
- **State machine with an append-only audit log.** An action goes from proposed to
  approved, then running, then succeeded or failed. A proposed action can also be
  rejected, or expire after 30 minutes or when its incident resolves. Each change
  writes an `audit_log` row in the same transaction. A trigger refuses UPDATE and
  DELETE on that table.
- **The executor is a host process** (`make executor`), not a container, and has no
  model in it. It logs in as `executor_svc`. That role can read the action queue and
  write an action's outcome, and it can only append to the audit log. It cannot
  approve, delete, or read incidents' contents. Before running anything, it checks
  the allowlist again. It runs fixed argument lists with no shell and a timeout, and
  never retries. It turns a flag off only if the flag still has the value the human
  approved. It expires an approval older than 5 minutes, or one whose incident has
  resolved. An action cut off by a crash is marked failed, so nothing runs twice.
- **No login.** Everything binds to 127.0.0.1. The operator types a name, and it is
  recorded with the decision. It is a label, not an identity. Two checks keep other
  web pages out:
  - decisions need an `X-Faultline-Console` header, which a cross-site page can only
    send after a CORS preflight, and neither the agent nor the Vite dev server ever
    approves one;
  - the agent checks the Host header, against DNS rebinding.
- **Scale consumer is deferred.** No scenario is fixed by adding consumers. A
  replica also costs memory this 8 GB laptop does not have.

## Consequences

- The console can only offer actions the code knows how to propose. A diagnosis
  that names a database or a broker gets no action and stays a human's job.
- Anyone who can reach 127.0.0.1:5173 can approve. That is acceptable for a laptop
  demo, but not for a shared host, which would need real authentication first.
- The executor must be running for approvals to take effect, and an approval it
  does not pick up within 5 minutes expires instead of running late.
- The console's Grafana links open Explore, which needs a Grafana sign-in. The
  anonymous role stays read-only, for dashboards only.

## Alternatives considered

- **Let the model choose the action.** It would put model output on the path to
  `docker restart`, and it would change the prompt the evals measured.
- **Executor in a container with the Docker socket.** That is root on the host
  inside the Compose network, next to services that read untrusted input.
- **Retry failed actions.** A restart that timed out may still be in progress. A
  human decides whether to try again.
