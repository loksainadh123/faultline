# Commit IDs before and after the history rewrite

On 2026-12-23, before the repository was made public, every commit's author
and committer email was replaced with the owner's GitHub noreply address. That
changed every commit ID. Nothing else changed: each commit keeps the same
files, author name, dates and message, in the same order.

Files written before the rewrite cite the old IDs, and they are left as they
were. The eval fixtures are recorded data and must stay byte-for-byte, and the
eval reports and `EVALS.md` record the commit each run used. To follow an old
ID, such as "commit 11a9dcf" in `EVALS.md`, find it in the table below.

| Old ID | New ID | Commit |
|---|---|---|
| `c35f448` | `d7e2b72` | chore: add repo skeleton, working agreement and env template |
| `21d55c2` | `4068d41` | feat(infra): add core compose profile with postgres, redis and redpanda |
| `6975439` | `ad329d3` | feat(infra): add Makefile entry points and core smoke test |
| `89ef44b` | `65627b7` | ci: add lint, secret scan and core smoke-test workflow |
| `a65ec42` | `a1cdc35` | docs: add ADRs 0001-0002, resource budget and phase 0 notes |
| `ca0e6ec` | `811cffc` | fix(ci): scan full history with pinned gitleaks binary |
| `433cb9e` | `1106e6b` | docs: record CI secret-scan fix in AI usage log |
| `94b4e48` | `dc0a94f` | feat(contracts): add JSON Schemas and examples for order and payment events |
| `f77f77d` | `4a80b68` | feat(order): add order-service with transactional outbox |
| `f09af16` | `e470237` | build: run order-service in the core stack with a small JVM |
| `ed83a68` | `cbb2633` | ci: run order-service tests and set up Java for lint |
| `477e083` | `4975a74` | docs: add outbox and Spring Boot 4 ADRs, record order-service memory |
| `8d5aa8a` | `b3592b9` | fix(ci): run the stack smoke test in smoke-core |
| `5f11ebf` | `fbb4ee4` | feat(provider-sim): add payment provider simulator with idempotency keys |
| `53d37ed` | `0f506f8` | feat(payment): add payment-service with idempotent charging and DLQ |
| `7249901` | `ee6fbf7` | build: run payment-service and provider-sim in the core stack |
| `a83350e` | `037a69e` | fix(ci): pin setup-uv to an exact release |
| `b78adae` | `6a982ec` | feat(inventory): add inventory-service with optimistic-locking reservations |
| `5b0c555` | `6129642` | feat(notification): add notification-service |
| `71114e2` | `7820897` | build: run inventory and notification services in the core stack |
| `ea5fc6b` | `cfc6929` | feat(loadgen): add k6 load generator for the core stack |
| `eb47918` | `2da0ad1` | test(e2e): follow one order through every service |
| `293b36f` | `ccf7ff4` | ci: run load and the end-to-end check in smoke-core |
| `8bde258` | `a2657d2` | docs(adr): record when a payment counts as failed |
| `a0dc207` | `0290337` | docs: close Phase 1 with load measurements and learning notes |
| `3146650` | `0ddddd5` | docs: record the dependencies approved for Phase 2 |
| `f5a6e38` | `5b31a8f` | feat(order): trace orders through the outbox and expose Prometheus metrics |
| `519fbba` | `bc4e063` | feat(payment): continue the order's trace and expose Prometheus metrics |
| `764c2b5` | `982357a` | feat(inventory): add OpenTelemetry traces and Prometheus metrics |
| `00d15d8` | `7684b21` | feat(notification): add OpenTelemetry traces and Prometheus metrics |
| `4e66f50` | `8e6762c` | build(compose): pass trace export settings to the four services |
| `c9d6557` | `5617339` | docs: approve the OpenTelemetry test starter |
| `889b394` | `e82106a` | fix: stop tracing health checks and Prometheus scrapes |
| `f46df28` | `084ad9b` | fix(inventory): leave ASGI send/receive spans out of traces |
| `7e8eddb` | `2dd5377` | feat(redpanda): publish consumer group lag every 15 s |
| `ae4e7d1` | `d63a08d` | feat(obs): add collector, Prometheus, Loki, Tempo and Grafana |
| `1a3f611` | `50b9ab4` | feat(obs): add services, messaging and resources dashboards |
| `1ea971f` | `48f8cd8` | test(obs): follow one order through traces, logs and metrics |
| `9aeaca2` | `12f8e46` | feat(obs): add six alert rules with promtool unit tests |
| `e45836e` | `ba0dd26` | feat(obs): route alerts through Alertmanager to the agent's webhook |
| `7dfd1a5` | `ac40623` | test(obs): check alert delivery end to end |
| `62cb538` | `9e4cdc6` | feat(deploy): record deploys in a deploy log and as Grafana annotations |
| `e5f6fad` | `393af05` | ci: run the alert rule tests and smoke-test the obs stack |
| `f905295` | `383360e` | fix(ci): free runner disk so Loki keeps accepting logs |
| `65601f1` | `b61c8ca` | fix(grafana): raise the memory limit to 320m |
| `6736034` | `90c32b6` | docs: measure core + obs under load and record ADR 0006 |
| `f762b9e` | `1fd5481` | docs: add Phase 2 learning notes, AI usage entry and README update |
| `825cba4` | `56831a3` | docs: approve PyYAML, pydantic, httpx and Toxiproxy for the chaos CLI |
| `67bf599` | `90df3a7` | feat(order,payment): read feature flags from a file that can change at runtime |
| `4d8be35` | `1dde7ce` | fix(inventory,notification): set up logging before building the app |
| `39bf38a` | `5764def` | feat(inventory,notification): read feature flags from a file that can change at runtime |
| `1e0ba7b` | `29a86f3` | build(compose): mount the feature flags directory into the app services |
| `1dd9aff` | `2c1725b` | feat(chaos): add Toxiproxy between three services and their dependencies |
| `d096b2d` | `5d50de3` | feat(deploy): change feature flags in a deploy and record them |
| `a4a32d7` | `5a9eb19` | test(chaos): check every Toxiproxy route and runtime flag reload live |
| `0ec2a9f` | `7623a64` | fix(inventory): seed a million units per SKU so load can't sell out |
| `b9d2701` | `c88f153` | fix(inventory,notification): keep consuming after a commit lost to a rebalance |
| `015ba5e` | `2ab8fd1` | fix(payment): count a 409 in-progress answer as a circuit breaker failure |
| `1f83efd` | `abd91a3` | feat(chaos): add the fault injector CLI with four scenarios |
| `f0c31d5` | `4a6d026` | build: run the chaos CLI's tests in make test, lint and CI |
| `ed81766` | `1c6487f` | feat(chaos): add deploy, rollback and restart actions and four signals |
| `701b492` | `208745f` | feat(payment): plant a receipt NPE and an inventory timeout behind flags |
| `b71f44a` | `456a881` | feat(order): emit order events as schema v2 behind a flag |
| `fbc43b2` | `941621b` | feat(inventory): plant leak, pool, CPU, latency and log faults behind flags |
| `40a2cc1` | `00cfa31` | feat(notification): stall the consumer while digest_batching is on |
| `1549ad1` | `9017640` | feat(chaos): add ten scenarios, including two with red herrings |
| `ebacd3f` | `27ef6c0` | build: add make chaos and make test-chaos, run two scenarios in CI |
| `fc46d46` | `0786339` | fix(compose): stop containers from swapping past their memory limit |
| `b0c3ad6` | `98f4ddb` | fix(compose): shrink k6 and Redis so a chaos run fits the memory budget |
| `eb292ed` | `bb8e195` | fix(tempo): set GOMEMLIMIT so Tempo isn't OOM-killed at its limit |
| `ce299a7` | `bf58e90` | fix(chaos): count memory pressure only when near the limit and climbing |
| `158e7f1` | `0d23a6f` | docs: record ADR 0007 (fault injection) and ADR 0008 (no swap) |
| `dd9dc83` | `2ea5fbb` | docs: add Phase 3 measurements, learning notes and AI usage entry |
| `a32119c` | `ea1e68e` | docs: approve the mcp SDK and pytest-cov for the MCP tool server |
| `742b6a1` | `bcf2441` | feat(mcp): add the tool framework: call ids, limits, redaction, logging |
| `7b170c1` | `bb5a959` | feat(mcp): add the service topology and get_service_topology |
| `6a0cd96` | `0978e37` | feat(mcp): add query_metrics templates and get_kafka_lag |
| `90540fb` | `4d1996d` | feat(mcp): serve the tools over stateless streamable HTTP |
| `70515aa` | `a7c27e2` | build(mcp): run the MCP server in the agent profile, test it in CI |
| `4c6c7b1` | `76f1eb3` | test(mcp): build fake credentials at runtime so the secret scan passes |
| `bea3785` | `10e7592` | refactor(mcp): share one JSON-over-HTTP client for every backend |
| `669754e` | `0847561` | feat(mcp): add search_logs over Loki |
| `c8293ea` | `3584f6d` | feat(mcp): add get_trace and find_slow_spans over Tempo |
| `82aaf56` | `7220177` | feat(mcp): add get_recent_deploys through a read-only database role |
| `00e6b96` | `f6a35bd` | test(mcp): call the log, trace and deploy tools in the live smoke test |
| `23d8fe9` | `5e14935` | refactor(mcp): move ToolCallError out of the toolkit |
| `7b395d9` | `50c35ef` | refactor(mcp): share the read-only query helper and test database |
| `5bf94fa` | `c845c54` | feat(mcp): add runbooks and embed their sections |
| `e2e180d` | `971af28` | feat(mcp): add search_runbooks over a pgvector index |
| `e891652` | `3c09ba8` | test(mcp): measure runbook search and check the indexer role live |
| `dd688d0` | `d81f96f` | fix(inventory,notification): start consumer metric series at zero |
| `27b70d5` | `e977027` | build(mcp): cap the tool server at three concurrent calls |
| `676d954` | `9b6910a` | test(mcp): send two orders in the live check, one scrape apart |
| `c655edf` | `0964822` | docs(postgres): correct the runbook row count in a comment |
| `eb85838` | `eb8e9e1` | docs: record ADR 0009 (MCP tool server) and ADR 0010 (runbook search) |
| `ae757ea` | `4c8e74a` | docs: add Phase 4 measurements, learning notes and AI usage entry |
| `99ff576` | `9169fd7` | feat(agent): add LLM providers behind one interface |
| `1729f95` | `4d5e93f` | build(agent): test the agent in make test, lint and CI |
| `13d284d` | `eee60f1` | feat(agent): add the diagnosis model and evidence verifier |
| `7f4fbb2` | `9ac79be` | feat(agent): call the MCP tools through a retrying backend |
| `52f8869` | `427de2c` | feat(agent): add the investigation loop with budgets and repair |
| `d126334` | `21c20c3` | feat(agent): group alerts into incidents and store investigations |
| `d50b371` | `ca13cd6` | build(redpanda): lower its memory to 576m to make room for the agent |
| `8c35442` | `7d4a9e8` | build(agent): run the agent in the agent profile, smoke-tested in CI |
| `c3f7533` | `c895bb9` | docs: record ADRs 0011 (agent loop), 0012 (LLM providers), 0013 (evidence verification) |
| `e67b1f3` | `ab0e519` | docs: add Phase 5 measurements, learning notes and AI usage entry |
| `ee2c88b` | `9d96830` | feat(agent): build the system prompt from parts for evaluation variants |
| `998acfb` | `4367a1c` | feat(chaos): name each red-herring scenario's misleading service |
| `50ff571` | `d20763e` | feat(evals): replay recorded incidents for variants V0-V3 and score them |
| `379ad5a` | `7eb82f9` | feat(chaos): let a caller act while the fault is in, before the revert |
| `d63c990` | `dc62b9b` | feat(evals): record live incidents with make up-eval and make eval-live |
| `d382137` | `e95a728` | ci: let the secret scan pass Kafka order keys logged as key=<uuid> |
| `a3dd9d6` | `eb2a15f` | docs: record ADR 0014 (record live, replay to compare) |
| `46a14ec` | `17b6181` | feat(evals): add the first live recording (provider-errors, V3) |
| `dcf41bd` | `7645b14` | ci: allow the start of a key=<uuid> order key that gitleaks cuts in a long line |
| `5935958` | `44c196c` | feat(evals): record all 14 scenarios live (27 runs, V3) |
| `abc018c` | `a76d60e` | feat(evals): record the second memory-leak-inventory run on a fresh stack |
| `18d4b88` | `1c60a80` | fix(chaos): say "no healthy baseline" when a run cannot start |
| `63733c3` | `e4102f8` | ci(evals): replay every fixture with the fake model on each push |
| `2925df0` | `a8df40d` | feat(evals): keep each replayed call that missed the recording |
| `5d3bcb3` | `abc6320` | feat(evals): replay all 28 fixtures with V0-V3 as the 6d baseline |
| `d24b434` | `a7db1e6` | build(mcp): mark mcp_observability as typed |
| `3ba877a` | `20d6ff2` | feat(evals): work out runbook searches in replay from an index snapshot |
| `3938c38` | `0b10146` | feat(evals): snapshot the runbook index and the recorded questions |
| `c61794e` | `8f0cdcb` | docs: record ADR 0015 (work out runbook searches in replay) |
| `dde7615` | `c66bb4e` | feat(evals): replay all 28 fixtures with V0-V3 and computed runbook searches |
| `5249c6d` | `e15904b` | docs(evals): generate EVALS.md from the live batch and the re-replay |
| `66c39a0` | `75427fb` | fix(agent): keep investigations from ending without a diagnosis |
| `42f54fa` | `817c495` | feat(evals): record how many evidence quotes the agent cut |
| `11a9dcf` | `edd447f` | docs: record ADR 0016 (fix the loop's mechanics, not the prompt) |
| `2275b7b` | `830fe09` | feat(evals): replay V3 on all 28 fixtures after the loop fixes |
| `dc692cf` | `a2919b1` | feat(evals): give reports from different commits their own EVALS.md sections |
| `a71942e` | `516f228` | docs(evals): add the after-fix V3 replay to EVALS.md |
| `ddf8e9f` | `ca1e57c` | docs: close Phase 6 (learning notes, AI usage, measured memory, README) |
| `46d7325` | `56e897c` | feat(agent): propose remediation actions from a diagnosis |
| `bdac7d1` | `bb7e96a` | feat(agent): queue proposals for human approval with an audit log |
| `0a2f0c2` | `2fe4e45` | feat(infra): add the executor_svc role with least-privilege grants |
| `ef8f122` | `5215a62` | feat(agent): run approved remediation actions with a host-side executor |
| `1ca6c24` | `7d2a66a` | feat(agent): show each incident's most severe alert in the list |
| `45bd986` | `872a589` | feat(console): add the incident console with approvals and eval reports |
| `39d0ce0` | `c77ef32` | build(console): add make console, make test-console, ESLint in lint, a CI job |
| `5088466` | `500886b` | feat(console): link evidence and tool calls into Grafana Explore |
| `97226e2` | `1d9e667` | docs(adr): 0017 human-approved remediation with a host-side executor |
| `857e130` | `507e38b` | docs: Phase 7 learning notes, measured memory and README |
| `9bb8a00` | `64cea62` | docs: Phase 7 AI usage entry |
| `5acf13e` | `f27ec84` | fix(deps): pin lz4-java and snappy-java to fixed releases |
| `51fe927` | `c5169f7` | build(docker): move the Java services to Temurin 21.0.13.1 |
| `98ceb9d` | `a8ada57` | build: add make audit, an OSV-Scanner pass over every dependency |
| `d68c955` | `cf5460d` | build(docker): drop all capabilities from the containers that run our code |
| `6473e9a` | `dccd9c4` | build(docker): restart Grafana when it stops |
| `b769a88` | `01fe246` | ci: pin every action to a commit and run make audit |
| `0ebde7d` | `0ac9fd1` | docs: security model, database roles and dependency scan results |
| `40cd089` | `df67308` | fix(console): show a diagnosis's second guess instead of crashing |
| `8da2793` | `dbfd07f` | build: add make up and make eval, the quickstart's names |
| `7fb852a` | `9b159e1` | docs: two-minute demo script, timed from a rehearsal with Gemini |
| `66f641d` | `59a258e` | docs(adr): 0018, no cloud deploy |
| `e515f93` | `f1b5d1f` | docs: README with measured results, the architecture as built and the quickstart |
| `85aa48c` | `924b711` | docs(resources): memory after the Phase 8 hardening |
| `9a0dd23` | `424f0da` | docs: Phase 8 learning notes; mark Phase 8 done |
| `cfc3287` | `5240171` | docs: AI usage for Phase 8 |
| `aec0d8f` | `9cff9fc` | docs: review plans for every phase; Phase 8 CI result |
| `35212e8` | `66a4156` | docs: completed reviews for every phase |
| `4bdbc76` | `37fa33e` | docs: replace demo placeholder with recorded incident GIF |
| `5dd2ba6` | `de62941` | docs: clarify the injection caption in the demo GIF |
| `3da28d7` | `cfe8ded` | docs: owner review of the demo GIF |
| `a962ca2` | `ee2201e` | fix(deps): upgrade Spring Boot to 4.2.1 for the Tomcat RewriteValve CVE |
| `9157813` | `3e8983f` | fix(agent): a new firing of an alert is not a repeat of a stale incident |
