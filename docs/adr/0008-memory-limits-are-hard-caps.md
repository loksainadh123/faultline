# 0008. Memory limits are hard caps: no swap for any container

- Status: Accepted
- Date: 2026-12-14

## Context

The memory budget (`docs/RESOURCES.md`) adds up `mem_limit`s and assumes a
container that needs more than its limit is OOM-killed. Docker does not work
that way by default: when only `mem_limit` is set, the container may also use
as much swap again (`MemorySwap` is twice `Memory`). The OrbStack VM has about
5.9 GiB of swap, so every limit was really a soft one.

Phase 3 measured the effect:

- The memory-leak scenario's first run, at 256 KiB leaked per reservation,
  reached 90% of inventory-service's 128 MiB limit (peak 0.903) but was not
  OOM-killed within the 300 s the run waits, so the scenario failed. With
  swap allowed, the kernel swapped the leaked pages out instead of killing
  the process. Raising the leak to 1 MiB was only a workaround.
- Under load with the chaos stack, Grafana held 25–53 MiB in swap while at its
  320 MiB limit, and Loki 3 MiB. After a long session of runs, Redpanda held
  96 MiB in swap. Every other container held none.

## Decision

Every container sets `memswap_limit` equal to its `mem_limit`, so it can't
swap at all. The smoke tests check this for every long-running container, next to
the existing `mem_limit` check.

## Consequences

- A limit means what the budget says: the sum of the limits is the most the
  stack can use. A container that outgrows its limit is OOM-killed instead of
  drifting slowly and silently into swap. For the four app services that is
  visible (`up == 0`, the ServiceDown alert); the observability containers
  are not scraped, so their kills show only in `docker ps` and their cgroups.
- The memory-leak scenario works at its original 256 KiB per reservation: the
  OOM kill came on its own, 121 s after injection.
- A leak now spends less than one 15 s scrape above 90% before it is killed
  (measured: 88%, then gone). The chaos CLI's memory check therefore means
  "above 80% and still climbing" rather than the alert's 90%; a flat JVM at
  84% doesn't match it. Tested with promtool.
- Containers near their limit now drop page cache instead of swapping, and are
  killed if their own memory doesn't fit. **Tempo was**, six minutes into the
  first full run of the scenarios. It is one Go process, so it now has
  `GOMEMLIMIT=200MiB`, and it survived the reruns. Under steady load with
  every dashboard query every 30 s, nothing was killed. Grafana is the
  tightest, with 246–275 MiB of anonymous memory against 320 MiB. It is the
  first limit to revisit if it is ever killed.
- macOS's own swap is unaffected. This only stops containers from swapping
  inside the VM.

## Alternatives considered

- **Keep swap and document it.** No config change, but the budget would then
  be up to twice the limits, and a leak would turn into slowness instead of a
  clear failure. That is the opposite of what the fault scenarios need.
- **Raise the limits of the containers that swapped.** Grafana and Redpanda
  would need about 50–100 MiB more each. That would break the ~3.5 GiB budget,
  and it treats the symptom: any container could still swap.
- **Disable swap in the OrbStack VM.** That works for the VM, but it is a
  per-machine setting that CI and other laptops wouldn't have. The Compose
  file goes wherever the code goes.
