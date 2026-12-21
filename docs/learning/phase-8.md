# Phase 8: security pass, README and demo, learning notes

## What we built

Phase 8 adds no feature. It checks what is there, makes it harder to attack,
and makes it easy to show:

| Piece | Where | What it shows |
|---|---|---|
| Dependency scan | `make audit`, `scripts/maven-sbom.py`, the `audit` CI job | OSV-Scanner over every lockfile, and over the exact jars each Java service runs |
| Vulnerable jars fixed | `services/{order,payment}-service/pom.xml` | lz4-java and snappy-java pinned past six advisories that kafka-clients brought in |
| Container hardening | `docker-compose.yml` (`x-hardened`) | `cap_drop: [ALL]` and `no-new-privileges` on the nine containers that run our code |
| Pinned CI | `.github/workflows/ci.yml` | every action pinned to a commit, with its release in a comment |
| Security model | `docs/SECURITY.md` | threats and defences, database roles, ports, secrets, what was scanned |
| Quickstart names | `make up`, `make eval` | the spec's quickstart, as aliases of `up-agent` and `eval-replay` |
| README | `README.md` | pitch, measured results, the architecture as built, quickstart |
| Demo | `docs/DEMO.md` | a two-minute script, timed from a rehearsal with Gemini |
| No deploy | ADR 0018 | why there is no `deploy/` |

## Key concepts

**A scanner only sees what it can resolve.** OSV-Scanner reads `uv.lock` and
`package-lock.json` completely: they list every package with its version. A
Maven `pom.xml` does not. Versions come from the Spring Boot parent and from
transitive dependencies. OSV resolved 17 of order-service's 113 runtime jars
from the pom. So Maven lists the jars it actually resolves
(`dependency:list`), and a 47-line script writes them as a CycloneDX SBOM that
OSV scans. An image scan of the built jars found the same two libraries and
nothing else, which confirms the SBOM is complete.

**Pin a transitive dependency where you control it.** kafka-clients 4.4.0, the
newest, depends on lz4-java 1.11.2 and snappy-java 1.1.10.7. A
`<dependencyManagement>` entry overrides those versions without forking
Kafka. The pins are patch releases of the same lines, the test suites pass,
and the pom comment says when to drop them.

**Capabilities are root's powers split into pieces.** A process running as
root in a container keeps a default set (change file owners, bind low ports,
send raw packets...). Our services run as a non-root user on ports above 1024
and need none of them. `cap_drop: [ALL]` removes them all, and
`no-new-privileges` stops a setuid binary in the image from getting them
back. Checked on the running container: `CapEff: 0000000000000000`,
`NoNewPrivs: 1`.

**A tag can move; a commit cannot.** `actions/checkout@v7` runs whatever the
`v7` tag points to today. If that repository is compromised, the tag can be
moved to malicious code that runs with the workflow's token. A commit hash
names exact content.

**A rehearsal is a test.** The demo rehearsal ran the whole path once with a
real model. It found a bug that 19 console tests missed (below), because the
tests' fixture never had a second guess in its diagnosis.

## Trade-offs we made

- **Image scans are not in CI.** The base images carry 75 (Java) and 85
  (Python) known vulnerabilities in OS packages. The fixable ones are in
  Ubuntu packages and in a pip that never runs. Failing CI on them would fail
  every build until upstream images move. The numbers and the remedy (bump
  the base images) are in `docs/SECURITY.md`.
- **Third-party containers keep their default capabilities.** Postgres, Redis
  and Grafana start as root and drop privileges themselves. Removing their
  capabilities needs testing each one, and they run code we did not write
  either way. They are pinned to exact tags instead.
- **`make audit` can fail an unchanged commit.** A new advisory published
  tomorrow fails the job. That is the point of the job; the CI comment says
  so.
- **No deploy (ADR 0018).** A tested deploy needs a card-verified cloud
  account, and the console has no login. A recording shows the same thing
  without either.
- **The demo uses `chaos inject`, not `make chaos`.** `make chaos` reverts the
  fault as soon as its signals show. The demo needs the fault to stay, so the
  approved fix is what repairs the shop.

## What broke, and what it taught

- **The console went blank on a real diagnosis.** The agent stores the second
  guess as `{service, category}`. The console typed it as a string and put
  the object in the page, which React refuses, so the whole page failed to
  render. The fixture in every console test had no second guess. Fixed, with
  a test that has one. Lesson: a type written by hand on the client is a
  claim about the server, and only real data tests it.
- **OSV failed when given a lockfile directory and an SBOM in one run**
  ("could not determine extractor"). They are now two runs.
- **A Makefile target that deleted a scratch file was blocked** by this
  session's safety check on `rm`. The image-scan target was dropped. The scans
  were run by hand, and their results went into `docs/SECURITY.md`.
- **`docker stop` on Toxiproxy took 77 minutes.** The clock jumped while it
  ran, which points to the Mac sleeping, not to Docker. It is noted, not
  explained.

## Measured in this phase

- `make audit`: no known vulnerability in any lockfile, or in the 113 and 144
  runtime jars of order-service and payment-service. Before the pins: 12
  findings in lz4-java and snappy-java.
- The hardened stack passed the whole CI smoke sequence locally: 210 checks,
  none failed. On the running order-service: `CapEff: 0000000000000000`,
  `NoNewPrivs: 1`. All 17 published ports bind to 127.0.0.1.
- Image scans (manual, `docs/SECURITY.md`): Java images 75 findings (83
  before the Temurin bump), Python images 85.
- The demo rehearsal with Gemini, `bad-deploy-npe` (`docs/DEMO.md`):
  - the alert fired 1:45 after injection;
  - the agent diagnosed in 50 s, with 9 model calls;
  - the executor ran the approved flag change 0.5 s after the click;
  - the alert resolved 1.5 minutes later.

  The service was right. The category was wrong, with the right one as the
  second guess, and one of two quotes was caught as unverified.
- Memory with `make up` under load: 1,833–1,936 MiB in use, 3,568 MiB of
  limits, the same as Phase 7 within run-to-run noise (`docs/RESOURCES.md`).

## Known gaps

- No authentication, no encryption between containers, no image signature
  checks (`docs/SECURITY.md`, "Out of scope").
- Base images carry known OS-package vulnerabilities; the image scan is
  manual.
- Redpanda has no authentication: anything on the Compose network can
  produce events.
- The demo's diagnosis gets the category right about half the time. The
  recording shows whatever the agent concludes.
- The README's demo GIF is a placeholder until the owner records it.

## Likely interview questions

**How do you know your dependencies are safe?**
I know they have no *known* vulnerabilities as of the last `make audit`. It
scans every lockfile and the exact jars each Java service runs, and it runs
in CI on every push. It found six advisories in two compression libraries
that Kafka's client brought in. I pinned fixed patch releases and reran the
tests.

**Why did you need an SBOM step? Doesn't the scanner read pom files?**
It reads them, but it can't resolve them fully without Maven: it found 17 of
113 runtime jars. Maven resolves the real list, and the scanner reads that.
I checked by scanning the built image, which found the same two libraries.

**What does `cap_drop: ALL` protect against?**
A compromised service process. Without capabilities, even code running as
root in the container couldn't change file ownership, bind low ports or open
raw sockets. Ours run as non-root anyway; this removes what's left and stops
setuid binaries from adding it back.

**Why pin GitHub Actions to hashes?**
A tag is a pointer the action's owner, or an attacker who took over their
account, can move. A hash can't be changed. Dependabot-style tools can still
update the hash with a reviewable diff.

**Why didn't you deploy it?**
The only free VM big enough needs a card-verified account in my name, so the
scripts would have been untested, and the console has no login. I wrote that
down as ADR 0018, with the shape a deploy would take: one VM, ports on
loopback, access over an SSH tunnel.

## What would change at 100× scale

- Image scanning in CI with an allowlist of accepted findings that expire,
  and base images rebuilt on a schedule.
- Signed images (cosign) checked at deploy time, and an SBOM published with
  each release.
- Secrets in a secret manager, not `.env`; short-lived database credentials.
- Network policies so each service reaches only its own dependencies, and
  authentication on Kafka (SASL with ACLs per topic).
