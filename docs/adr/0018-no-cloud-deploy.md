# 0018. No cloud deploy: Faultline stays a local stack

- Status: Accepted
- Date: 2026-12-21

## Context

The spec makes a deploy optional: "optional deploy to a single free-tier cloud
VM (scripts in `deploy/`)". The constraint above it is $0, and a deploy has to
keep the safety properties the local stack has.

What a deploy would need:

- **Memory.** The demo stack (`make up`) uses 1,827–1,888 MiB under load,
  against 3,568 MiB of limits (`docs/RESOURCES.md`), plus the console and the
  executor on the host. The small free VMs from the large clouds have about
  1 GB, so they cannot run it.
- **A free VM big enough.** Oracle Cloud's Always Free tier offers Arm VMs
  with enough memory. It needs an account in the owner's name, verified with
  a payment card. The scripts could not be tested without that account.
- **No login.** The console and the agent have none. They are protected by
  binding to 127.0.0.1, by a custom header that a cross-site request cannot
  send, and by Host checks (`docs/SECURITY.md`). On a public address, anyone
  who found the port could approve remediation.
- **The executor controls Docker.** It restarts containers and changes
  feature flags. On a VM it would hold that power on a machine reachable from
  the internet.
- **A model key on a server.** The Gemini key would live on the VM, and so
  would its free-tier quota.

## Decision

- **No deploy, and no `deploy/` directory.** Faultline runs only on the
  owner's machine with Docker Compose, as in the README's quickstart.
- **The demo is a recording.** The script is `docs/DEMO.md`, and the README
  has a place for the GIF.
- **If a deploy is ever wanted**, its shape is already settled. One Arm VM,
  the same Compose file, every port still bound to 127.0.0.1, and access only
  through an SSH tunnel. It would not be a public address with a login added
  later. That would be its own phase, tested on a real VM before anything is
  claimed.

## Consequences

- Nothing in the repository is untested. A `deploy/` script that has never
  run would be a claim the project could not back.
- Reviewers cannot click a live URL. They get the recording, `EVALS.md`, and
  a stack that starts with `make up`.
- The security model stays simple: one machine, one user, everything on
  loopback.

## Alternatives considered

- **Oracle Always Free with deploy scripts.** It fits in memory and costs
  nothing, but it needs the owner's card-verified account, and the scripts
  would ship untested.
- **A paid VM for the demo.** It breaks the $0 rule.
- **A public deploy behind a login.** It would add authentication, TLS and
  secret handling: features outside the spec, for a demo that a recording
  covers.
