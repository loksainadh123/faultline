# Demo: a bad deploy, from alert to approved fix (2 minutes)

The recording shows one incident end to end:

1. A payment-service deploy turns on a feature flag whose code throws.
2. An alert fires, and the agent investigates through read-only tools.
3. Its evidence opens in Grafana.
4. A person approves the fix the agent proposed.
5. The executor runs it, the shop recovers, and every step is in the audit log.

The fault is `bad-deploy-npe` (`chaos/scenarios/bad-deploy-npe.yaml`).

The whole thing takes about 6 minutes in real time, so the recording cuts
twice: while the alert's rule waits, and while the agent works. The times
below come from a rehearsal on 2026-12-21 with Gemini
(`gemini-3.5-flash-lite`, free tier) on the 8 GB laptop.

## What the rehearsal measured

| Time (UTC) | Event | After injection |
|---|---|---|
| 12:14:22 | `chaos inject bad-deploy-npe` starts; the deploy finishes 11 s later | 0:00 |
| 12:16:07 | `ConsumerLagGrowing` fires for payment-service | 1:45 |
| 12:16:17 | The incident appears in the console, `pending` | 1:55 |
| 12:16:47 | The investigation starts, after the 30 s wait for related alerts | 2:25 |
| 12:17:37 | Diagnosis stored and `unset_flags` proposed: 9 model calls, 50 s | 3:15 |
| 12:18:34 | Approved in the console | 4:12 |
| 12:18:35 | The executor turns the flag off (0.5 s after the approval) | 4:13 |
| 12:20:07 | The alert resolves; the lag is back to 0 by 12:20:33 | 5:45 |

Each model call took about 6 s: the agent's client-side limit is 10 requests
a minute, for the free tier.

The agent's answer in the rehearsal:

- **Service:** payment-service. Right.
- **Category:** `poison_message`, with `bad_deploy`, the right one, as its
  second guess.
- **Evidence:** two pieces. The NullPointerException quote checked out. The
  other quoted the alert's text against a tool result that does not contain
  it, so the verifier lowered the confidence from 100% to 50% and marked the
  incident `needs human`.

That matches the recorded evals: `EVALS.md` has this scenario's category right
in 1 of 2 live runs and 0 of 2 in the latest replay. The proposed fix does not
depend on the category. It comes from code: flags are set on the service the
diagnosis names.

## Before recording

1. Fill in `.env` with `LLM_PROVIDER=gemini` and `GEMINI_API_KEY` set. One run
   uses about 10 model requests and a few embedding requests.
2. Start the stack and the host processes, each in its own terminal:

   ```bash
   make up          # wait until it returns: every container healthy
   ```

   ```bash
   make console     # open http://127.0.0.1:5173
   ```

   ```bash
   make executor    # leave it running
   ```

3. Sign in to Grafana at http://localhost:3000 in the same browser. Explore
   links need a sign-in; the admin password is `GRAFANA_ADMIN_PASSWORD` in
   `.env`.
4. Check that nothing is active. `chaos revert` should print only `reverted`,
   with no `revert:` line before it, and every file in `.chaos/flags/` should
   be `{}`:

   ```bash
   cd chaos && uv run chaos revert
   ```

5. Start load and give it 90 s, so the dashboards show a healthy baseline and
   no alert is firing:

   ```bash
   make load RATE=2 DURATION=15m
   ```

6. Type an operator name into the console once. It is kept for later
   decisions.

Use `chaos inject` rather than `make chaos` here. `make chaos` reverts the
fault by itself as soon as its signals show, so the fault would be gone before
anyone approved a fix. `inject` leaves it in place, so the approved action is
what repairs the shop. This scenario needs no Toxiproxy, so `make up` is
enough.

## Script

| Clip time | On screen | Say |
|---|---|---|
| 0:00–0:12 | Console incident list, empty for today; beside it Grafana's "Faultline / Services" dashboard: 2 orders/s, no 5xx | "A small shop: Java and Python services on Kafka, Postgres and Redis, with metrics, logs and traces. Faultline puts an AI on-call copilot on top of it." |
| 0:12–0:25 | Terminal: `cd chaos && uv run chaos inject bad-deploy-npe` | "I'll break it the way real incidents start: a deploy. Version 2.5.0 of payment-service turns on a new receipt format, and that code throws for every order." |
| **cut** | The alert's rule waits about 2 minutes | |
| 0:25–0:40 | Grafana's "Faultline / Messaging" dashboard: payment-service's consumer lag climbing. Console: the new incident, `investigating` | "Payments stop and the Kafka backlog grows. Alertmanager pages the agent. It groups related alerts for 30 seconds, then starts investigating." |
| **cut** | About 50 s of model calls | |
| 0:40–1:05 | Incident page: the Investigation section, step by step (topology, Kafka lag, metrics, log search, runbook search, submit) | "Every step is a read-only tool call with a size and time limit. The model never sees raw secrets, and it treats tool output as data, not instructions." |
| 1:05–1:25 | The Diagnosis and Evidence sections: one quote verified, one not; confidence lowered; second guess `bad deploy` | "The agent has to cite evidence, and code checks each quote against the tool output it cites. One quote isn't there, so its confidence drops and it asks for a human. Right service; its first category is wrong, and the right one is its second guess." |
| 1:25–1:35 | On the verified evidence, click "From tool call …" to jump to its log search, then "Open in Grafana Explore": the NullPointerException in Loki | "Any piece of evidence opens in Grafana with the exact query the agent ran." |
| 1:35–1:50 | Back in the console, Remediation: "Turn off feature flags on payment-service". Type a note, click Approve. The executor's terminal logs the action; the card shows `succeeded` | "The fix is proposed by fixed rules, not by the model, and nothing runs until a person approves. A separate executor, with no model in it, runs only approved, allowlisted actions." |
| 1:50–2:00 | The Audit trail: proposed, approved, started, succeeded. Grafana: the lag falling to 0 | "Every step is in an append-only audit log. The backlog drains and the alert resolves on its own." |

The lag takes about 2 minutes to drain. Either cut once more before the last
Grafana shot, or end on the audit trail.

## After recording

```bash
cd chaos && uv run chaos revert   # clears the active scenario; redeploys payment-service without the flag
```

The load run stops by itself when its `DURATION` ends. `make down` stops the
stack.

## If it goes differently

- **The diagnosis names another service.** Then no flag proposal appears,
  because flags are set only on payment-service. That is a real outcome, and
  `EVALS.md` counts it. To record again, run `chaos revert`, wait for the
  alert to resolve, and inject again.
- **The action expires.** A proposal must be decided within 30 minutes. An
  approval must be picked up by the executor within 5 minutes, or it expires
  rather than running late. Keep `make executor` running before approving.
- **No alert after 3 minutes.** Check that load is running (`make load`). With
  no orders there is nothing for payment-service to fail on.
- **The free-tier quota is spent.** The investigation fails with a 429 after
  its retries, and the incident shows the error. Wait for the quota to reset.
- **The model's suggestion shows `\n`.** The model wrote escaped newlines into
  its free-text suggestion. The console shows model text exactly as written,
  and that text is advice only; it never runs.


## Recorded GIF (2026-12-21)

[`assets/demo.gif`](assets/demo.gif) is a 120-second live browser capture,
sampled at 2 frames/s and exported at 1120 × 788. Waiting periods and failed
browser shots are cut; captions describe the observed run. It uses the real
Gemini provider, not scripted model responses or mocked API results.

The injection caption (seconds 14–24) was reworded after recording. The
frame is taken just after the injection, so lag still reads 0, and the DLQ's
725 records are left over from earlier runs. The caption now says both. Only
that caption bar changed; every other pixel is as recorded.

The incident is `732e3515-707b-48b8-ad0a-33eb8076515e`. The investigation took
90.361 seconds and recorded 10 tool calls. As in the rehearsal, it identified
payment-service but chose `poison_message`, with `bad_deploy` as its second
guess. This time one of three quotes verified, reducing confidence from 100%
to 33%. These are recording details, not additional evaluation scores.

The project owner explicitly approved turning off `new_receipt_format` in
chat. That decision was entered in the console as `sainadh`, with the note
“Approved by project owner for the demo.” The action succeeded at
18:50:32 UTC, and the audit records proposed, approved, started and succeeded.
The final dashboard shot shows payment-service's backlog returning to zero;
ConsumerLagGrowing and HighErrorRate also resolved. The run does not claim
that every alert resolved: HighLatencyP99 and the historical DLQGrowth window
were still firing at the final check.

The verified log result was truncated and had no Explore link. The GIF shows
another recorded log query in Grafana Explore after the audit shot, and labels
that distinction. Grafana restarted during capture; failed shots were excluded.
The GIF is silent and uses captions instead of the script's spoken narration.
