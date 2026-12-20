# Phase 6: evaluation harness, learning notes

## What we built

A harness that answers "how good is the agent, and which part of it helps?"
with numbers measured against ground truth. Each fault is broken live once,
recorded, and replayed against four agent variants with no Docker stack
(ADR 0014). The results are in `EVALS.md`, which is generated and never edited
by hand.

```mermaid
flowchart LR
  subgraph live[Live: make up-eval, make eval-live]
    chaos[chaos runner: baseline, inject, signals] --> wait[wait for alerts, settle 30 s]
    wait --> agent[V3 investigates through the real MCP tools]
    agent --> sweep[sweep: about 105 standard calls]
    sweep --> fixture[(fixture JSON)]
    fixture --> revert[revert, wait for recovery]
  end
  subgraph replay[Replay: make eval-replay, no stack]
    fixture --> rt[ReplayTools: exact, computed runbook search, closest window, miss]
    idx[(runbook index snapshot + question cache)] --> rt
    rt --> v[V0 / V1 / V2 / V3 on the same loop]
    v --> score[score against ground truth]
  end
  score --> report[(report JSON)] --> evals[EVALS.md]
```

| Piece | Where | What it shows |
|---|---|---|
| Variants | `evals/src/evals/variants.py` | V0 no tools, V1 no runbooks, V2 all tools, V3 + topology reasoning + evidence checks; each adds one thing |
| Fixture | `fixture.py` | ground truth, alerts, tool schemas and every recorded tool result of one live run |
| Live recorder | `live.py` | runs inside `chaos run`: alerts, settle, investigate, sweep, save, then revert |
| Tool backends | `tools.py` | restrict, record or replay tools behind the agent's `ToolBackend`; the loop doesn't know which |
| Runbook search in replay | `runbooks.py`, `evals/runbook-index/` | ranks a snapshot of the index as the live tool does (ADR 0015) |
| Scoring and report | `scoring.py`, `report.py` | accuracy rules, Wilson intervals, one section per agent commit |
| Loop fixes | `agent/src/incident_agent/loop.py`, `diagnosis.py` | cut long quotes, a repair in the final turn, a steps-left notice (ADR 0016) |
| Make targets | `up-eval`, `eval-live`, `eval-replay`, `eval-report`, `eval-smoke`, `eval-index-runbooks` | |

## Key concepts

**Ground truth comes from the fault injector.** Every scenario's YAML says
which node is at fault and in which category. The agent never sees that file:
it sees only the alerts and its tools. So "right" is a fact about the run,
not anyone's opinion.

**Record once, replay many times.** A live run takes about 13 minutes
(median), most of it waiting for a clean baseline, the alerts' `for:` and
the recovery. Comparing four variants live would multiply that by four, and
every run would see a slightly different incident. Recording the tool
results once gives every variant exactly the same incident, and a replay
needs no Docker, so it costs only model requests.

**The sweep fills in what the live agent didn't ask.** A variant may ask a
question the recorded V3 run never asked. Right after the investigation, the
recorder makes about 105 standard calls taken from the tools' own schemas:
every metric template for every service, every consumer group's lag, every
log source at three levels, slow spans, recent deploys, and one runbook
search per category. All ten categories are searched, so the sweep doesn't
point at the answer.

**Replay is honest about its gaps.** `ReplayTools` answers a call from an
exact recording, then from a computed runbook search, then from the closest
recording that differs only in its time window. Anything else gets an error
result and counts as a replay **miss**. Every report shows the misses, and a
high miss rate means a replayed score is less like a live one.

**A runbook search can be recomputed exactly.** It reads only repository
files and an embedding, so replay ranks a committed snapshot of the index
(ADR 0015). Before that, 165 of the 232 replay misses were runbook searches,
and V3 scored 8/28 replayed against 15/28 live: the variants were measured
against the recording's gaps more than against each other. The check: all
327 recorded searches came out byte for byte identical when recomputed.

**Each variant adds one thing.** V0 sees only the alert text. V1 adds the
tools without runbooks, V2 adds runbook search, and V3 adds topology-aware
reasoning plus evidence verification. The loop (budgets, one repair,
repeated-call guard, redaction) is the same for all four, so a difference
between neighbours belongs to the one thing added.

**Small samples need intervals.** 28 runs per variant means a 95% Wilson
interval of about ±18 points. 17/28 is "somewhere between 42% and 76%".
Rerunning V3 with almost the same code changed 7 of 28 answers, so a gap of
one or two right answers says nothing.

**A failed run counts as wrong.** Leaving it out would reward a variant for
giving up. Accuracy is judged on the diagnosis the model submitted, before
verification lowers its confidence: verification changes how far to trust an
answer, not the answer itself.

**Fix the loop, not the prompt (ADR 0016).** There is no held-out set: the
same 28 incidents choose the fixes and measure them. A prompt rule written
with the failures in view would raise the score on these incidents without
saying much about new ones. So only mechanical faults that hit every
scenario alike were fixed, and the service-vs-database confusion stays a
known weakness.

## Results (from `EVALS.md`)

Root cause right (service and category), model gemini-3.5-flash-lite:

| Run | V0 | V1 | V2 | V3 |
|---|---|---|---|---|
| Live, 28 incidents | – | – | – | 15/28 |
| Replay at c61794e | 2/28 | 9/28 | 17/28 | 17/28 |
| Replay at 11a9dcf (after the loop fixes) | – | – | – | 16/28 |

What the numbers do and don't say:

- **Tools matter most.** V0 got 2/28 and V1 9/28. **Runbooks help:** V2 got
  17/28. The intervals of V1 and V2 overlap only between 42% and 51% (18–51%
  and 42–76%).
- **V3 adds nothing measurable to accuracy over V2** (17/28 each). What V3
  changes is trust: unverified evidence lowers its confidence and sends the
  incident to a human, which it did in 16 of 28 runs of
  the replay at c61794e.
- **The fixes did what they were for:** runs with no diagnosis went from 5
  to 0. Root cause went from 17 to 16, inside the noise. The steps-left
  notice barely moved the number of runs that hit the step budget (15 to 14).
- **Hallucinated evidence is high:** 46 of 74 evidence items in the
  after-fix V3 run did not verify. On the 23 runs that diagnosed both
  times it went from 33/66 to 37/61. The cut quotes are not the cause: runs
  with a cut had 14/24 unverified, and runs without one had 32/50.
- **Live V3 diagnosed in 99 s from the first alert** (median; p90 131 s),
  and in 297 s from the injection, which includes the alerts' `for:` waits.
- **Estimated cost at paid list prices:** $0.04 per V3 incident. The runs
  themselves used the free tier.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Record live, replay variants | live behaviour of V0–V2 | the same incident for every variant; no Docker for scoring |
| A standard sweep in each fixture | about 1 min per run, bigger fixtures | fewer replay misses for questions the live agent didn't ask |
| Plain JSON fixtures, about 7.6 MB | a smaller repo (gzip was 8× smaller) | gitleaks scans them; diffs are readable |
| Recompute runbook searches | 510 KB of index and cache files | V2 and V3 scored on the incident, not on the recording's gaps |
| One repeat per variant | tighter intervals | a full V0–V3 replay in about 41 hours of free quota |
| Fix only the loop's mechanics | probably a higher score on these 28 | a score that still means something on new faults |
| Agent runs on the host in live evals | testing the agent container | no second agent spending quota on the same alerts; 128 MiB saved |

## What broke, and what it taught

- **gitleaks flagged order ids as API keys.** Consumers log the Kafka key as
  `key=<uuid>`, and the generic-api-key rule matched it. The first allowlist
  limited the exception to `evals/fixtures/`, but gitleaks 8.30.1 then
  skipped every file in that folder: planted fake keys went unreported. The
  allowlist now matches only `key=` followed by a lowercase UUID, anywhere.
- **gitleaks reads big files in chunks.** A chunk boundary inside a long
  fixture line left half a UUID, which the regex didn't allow. It now also
  allows the start of a UUID, and the planted keys are still caught.
- **Five hours of live runs filled the Mac's swap.** Swap grew from 3.5 GB to
  8 GB, and afterwards `POST /orders` p99 stayed at 1.3–1.6 s while the
  database pool and the JVM looked healthy. A trace showed a 1.25 s gap
  before the first query. Restarting the stack fixed it: memory-leak
  recovery took 93 s instead of over 600 s. That macOS paged out part of the
  Docker VM is a hypothesis that fits, not a proof. The rule now: restart
  the stack every few hours of live runs, and run memory-leak last.
- **Replay misses distorted the first comparison.** V3 scored 8/28 replayed
  against 15/28 live. Counting the misses by tool showed most were runbook
  searches, which led to ADR 0015.
- **A network drop looked like a spent quota.** The first auto-resume job
  would have waited a whole day after a connection error. It now waits 15
  minutes for that, and until the reset only for a real quota error.
- **The report averaged two agent versions together.** Two replay reports
  from different commits landed in one section. Reports are now grouped by
  commit.
- **Two agent faults lost whole runs.** A quote over 200 characters failed
  the diagnosis after its single repair, and a text reply in the forced
  final turn failed at once. Both are fixed in the loop (ADR 0016).

## Measured in this phase

- **Tests:** evals 74 tests with 100% coverage, agent 203 with 99%;
  `make eval-smoke` replays all 28 fixtures with the fake model on every CI
  push.
- **Live batch:** 28 runs of 14 scenarios, every fault detected by an alert.
  Per run, median: baseline about 61 s, fault to firing alert 202 s, agent
  about 68 s, sweep about 1 min, recovery about 225 s.
- **Memory:** see `docs/RESOURCES.md`, Phase 6.
- **Replay time:** the full V0–V3 replay of 28 incidents took about 41 hours
  (parts of three daily free-tier quotas); the V3-only replay took 26 minutes.

## Known gaps

- **No held-out set.** Every number comes from the same 28 incidents that
  chose the fixes. New scenarios recorded later would be the real test.
- **One repeat.** Seven of 28 V3 answers changed between two replays. Several
  repeats would give a run-to-run spread to compare against.
- **Replay isn't live.** V0–V2 never ran live, and 10 of 233 V3 calls in the
  after-fix replay were misses.
- **Service vs its database** is still confused (for example
  inventory-service-db named for inventory-service). Left alone on purpose.
- **Evidence checks prove quotes exist, not that they support the answer.**
  And more than half of V3's evidence items didn't verify.
- **One model.** Everything was measured on gemini-3.5-flash-lite.

## Likely interview questions

**How do you evaluate an LLM agent?**
Against ground truth I control: the fault injector knows the root cause. I
record each incident live once, replay it against variants that each add
one feature, and report accuracy with confidence intervals, plus the
failures, the evidence that didn't verify, and the replay's own gaps.

**Why not just run every variant live?**
Each live run takes about 13 minutes on an 8 GB laptop, and no two runs see
exactly the same incident. Replay gives every variant the same tool results,
costs only model requests and needs no Docker.

**How do you know replay matches live?**
I measure where it doesn't: every call a replayed variant makes that wasn't
recorded is counted as a miss. When misses were high, I found most were
runbook searches and made those exact. All 327 recorded searches recomputed
identically.

**Your V3 isn't more accurate than V2. Is it pointless?**
For accuracy on these 28 incidents, yes, it adds nothing measurable. It
changes how far an answer is trusted: unverified evidence sends the incident
to a human. That matters more for an on-call tool than one more right answer.

**Isn't 28 incidents too few?**
Yes, which is why every rate has an interval and I don't claim one- or
two-run differences. The big differences (V0 2/28 against V2 17/28) are
clear anyway.

**Why didn't you tune the prompt to fix the database confusion?**
I'd be tuning on my test set. The score would go up without telling me
whether the agent got better on faults it hasn't seen.

## What would change at 100× scale

- **A held-out set and repeats:** record new incidents only for testing, and
  replay each several times to measure the spread.
- **Live sampling in production:** score a sample of real incidents after the
  postmortem settles the root cause.
- **Paid quota and parallel replays:** the bottleneck here is the free tier,
  not compute.
- **Several models:** the provider abstraction already allows it, but the
  results would need a section per model, as they now have one per commit.
- **Fixture storage outside git** once fixtures pass a few hundred MB, with
  hashes in the repo so a report still names exactly what it scored.
