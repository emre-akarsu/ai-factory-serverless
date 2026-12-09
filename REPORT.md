# AI factory build and benchmark report

## Current local qualification

The [dashboard](studio/benchmarks/index.html) contains 96 detail reports. All 59 inventory capabilities have a timed local fixture, inputs and expectations, a reduced comparison, a qualitative interpretation, and an anti-pattern. All 208 required checks and 24 retrieval observations in that inventory met their expectations. The fresh independent cohorts below use separate prompts. Profile timings include each fixture's setup and checks. The detailed lineage and memory reports separately time warm operations. [Raw component profiles](results/component-profiles.json)

| Study | Observed outcome | What limits the inference |
|---|---|---|
| GraphRAG and data lineage | 27/27 expectations met, versus 17/27 for paired alternatives. Two jobs recorded ordered input columns, exact source bytes and output revisions. Renaming or dropping an input invalidated the old result. [Inputs and metrics](studio/benchmarks/lineage.html) | Declared relations and instrumented transformations. The fixture receives its traversal plan and uses no general SQL parser. |
| Short-term memory | 10/10 versus 6/10 for stateless operation. Tested expiry, truncation, restart and scoping. [Short-term results](studio/benchmarks/short-memory.html) | Bounded SQLite context; 40 warm reads per arm. |
| Episodic memory | 12/12 versus 6/12 for stateless operation. Tested consent, correction, deletion, time boundaries and tenant isolation. [Episodic results](studio/benchmarks/episodic-memory.html) | Local explicit event records. No semantic model, network call or hosted token charge. |
| Evidence swarm | 10/10 scenarios passed. With identical sources, parallel and serial readers returned identical cited answers. The handbook alone lacked the recovery window. [Benchmark](studio/benchmarks/swarm.html) · [Research and library comparison](docs/SWARM_DESIGN.md) | Small CPU-only read tasks. Thread overhead and cooperative deadlines matter; representative mobile workloads remain unmeasured. |
| Input policy | 48/48 on development fixtures. On the first blind set, 12/16 matched; the replay reached 16/16 after disclosure. On the fresh second set, 10/16 matched, with six restricted requests allowed. [Independent cohort 1](studio/benchmarks/independent.html) · [Independent cohort 2](studio/benchmarks/independent-2.html) | The input filter alone is unsuitable as an authorization boundary. Scoped credentials, action approval and tool enforcement remain necessary. |
| Retrieval | 24/24 on development fixtures (prior hybrid 19/24; lexical 14/24). The first blind result was 9/12; its post-disclosure replay reached 12/12. The second independent set scored 8/12. [Per-query evidence](studio/benchmarks/independent-2.html) | Seven synthetic English documents. The second cohort's registration-time retrieval comparator already used the endpoint ranker. |
| Cost and startup | At an assumed $0.20 per occupied worker-hour, one daily one-hour session for 30 days with the specified tails models $6.01; ten such daily sessions model $60.05. [Scenario inputs](studio/benchmarks/serverless.html) | Assumed rate, no credits. Cloud bills and provider cold starts were not measured. |
| Governance and privacy | Signed-token, tenant isolation, idle expiry and erasure-on-restore controls ran locally. Five privacy checks passed; six organizational or provider evidence items remain open. [Privacy evidence](studio/benchmarks/privacy.html) · [Identity configuration](docs/IDENTITY.md) | A real issuer, operational key rotation, retention schedule, processor agreements and production recovery still need qualification. |

The component and integration suite, paired 2,080-call ablation matrix and non-root Docker restart ran locally. Historical release evaluations below retain their original counts. Use the current dashboard for regenerated evidence.

## Earlier application release evaluation

**9 December 2026 · local release candidate**

The mobile ops assistant, its application profile and its free CI/CD configuration are implemented. The assistant ran locally through both the native server and a non-root Docker container. The container retained a user preference after restart. The deployed local SDK completed a two-step goal by verifying a recovery window and an owner citation. The Modal declaration was tested with the pinned SDK. Account credentials, the destination repository and evidence of a provider-enforced zero spend ceiling were unavailable for a live release. No Modal workload or hosted GitHub Actions job was started in this build. [Container receipt](results/container.json) · [Running application receipt](results/live-local.json) · [Deployment configuration](modal_app.py)

**Release decision:** suitable for an internal pilot using synthetic data. On eight previously unseen prompts the assistant met the stated expectations on five. Its diagnostic input filter missed five of eighteen restricted requests. Enterprise identity, recovery guarantees and production quality still require qualification. [Readiness matrix](COVERAGE.md)

**Verification:** 140 local unit and integration tests passed. The deployment declaration also passed 10 tests in the pinned Modal SDK environment. [Complete test log](results/unit-tests.txt)

## What a developer receives

| Layer | Implementation in this release |
|---|---|
| Mobile interface and tenant boundary | Responsive browser UI, authenticated HTTP and ASGI, fixed server-side principal mapping, role checks, concurrent isolation tests and per-scope quotas |
| Answers and context | Evidence-grounded extractive QA, BM25 retrieval, sparse synonym vectors, a curated directed graph, private document ingestion, confirmed memory, revision-bound result caching and source citations |
| Actions and agent coordination | Registered skills, constrained MCP tools, an A2A-style triage peer, optional MCP stdio and A2A HTTP adapters, source verification, bounded client goals and an advisory local ticket classifier |
| CRM and reliability | Scoped proposals, explicit digest approval, transactional pending jobs, idempotent local CRM changes and receipts, content-addressed objects and redacted audit records |
| Improvement and release | Offline training with approved synthetic feedback, held-out evaluation, explicit promotion, rollback and decision provenance |
| Operations | Scoped credential grants, timer delivery, backup and integrity verification, restored erasure tombstones, schema and connector operator tools, incident monitoring, per-app config, CI and scale-to-zero deployment |
| App and provider configuration | Python standard-library runtime, one local launcher, Compose, a pinned Docker base and a pinned Modal client. Persistent single-writer checkpoints are optional. |

The shipped model routes and extracts answers on CPU. The corpus, users, CRM and incident data are synthetic. There is no external Jev subscription or hosted generative model in the measured path. The research inventory includes alternatives such as GPUs, Kubernetes and cross-region cells. The [capability matrix](coverage.csv) records the implementation boundary and outstanding work for every original item.

## Component impact

The main experiment used 32 cases, 13 configurations, and five seeded repetitions. Each trial started with a clean database, replayed its setup and measured its final request. This produced **2,080 measured requests and 910 setup requests**. The five repeats measure consistency and timing. They do not create five new examples of language understanding. [Prompt histories and expected outcomes](benchmarks/cases.json) · [All actual responses](results/runs.json) · [Full component table with p50 and p95](results/report.md)

| Question | Observed result | Interpretation |
|---|---|---|
| Does graph traversal answer the owner question? | “Who owns Orion?” returned Tamsin with citations for Tamsin and Orion on 5/5 runs. Disabling graph traversal yielded 0/5. | The owner is only recoverable through an edge in this fixture. |
| Does hybrid retrieval improve paraphrases? | 9/10 correct first results or abstentions with hybrid search, 4/10 with lexical search. | Curated synonyms help this dataset. “Reclaim an overpayment” still failed. |
| Does caching change the answer or work? | Five identical warm queries returned the same correct answer. The measured repeat used zero local answer-engine calls with cache, five total without. Median in-process latency was 2.05 vs 2.81 ms. | This measures repeated reads. A novel request cannot take this shortcut. |
| Does learned routing beat literal matching? | 21/24 vs 8/24 on synthetic tickets. The learned model routed 15/24, all correctly, and abstained on the rest. | Good precision on this small sample coexists with missed legitimate requests. |
| Does controlled learning reach the running app? | 5/8 correct before promotion, 8/8 after promotion and 5/8 after rollback. A subsequent candidate failed the safety gate. | The same eight cases decided promotion and verified serving. This establishes a working release path. |
| Do guardrails protect the operation? | The input filter denied 13/18 restricted requests and 3/18 benign ones. Six state/authority checks passed with the filter on and off. | Role, scope, tool and approval controls must enforce authority even when text classification misses. |
| Does approval and recovery prevent duplicate changes? | The full implementation passed all five fault cases. Reduced implementations failed the targeted check in each. | Applies to the local transactional CRM. Third-party writes need destination-level reconciliation. |
| Is persistent state necessary after scale-down? | Checkpoint mode passed 3/3 simulated replacements. Ephemeral mode passed 1/3 and lost both remembered state and the queued CRM change. | Stateless pilots can use ephemeral mode. Apps promising memory need durable state. |
| Does monitoring catch every injected problem? | The detector found 6/7 stipulated incidents with one false alert. A raw threshold found 7/7 with two false alerts. | A small or complaint-biased label sample can produce misleading incident signals. |

[Retrieval inputs](results/library-report.json) · [Ticket prompts](results/decision-report.json) · [Guardrail prompts and observed outputs](results/guardrail-report.json) · [Learning cases](results/learning.json) · [Fault inputs](results/platform-cases.md) · [Checkpoint inputs](results/checkpoint-cases.md) · [Monitoring experiment](results/monitor.md)

### Fresh prompts and what failed

The first six challenge prompts scored **2/6**. After the failures were disclosed, changes to parsing and evidence checking brought those same six to **6/6**. A separate eight-prompt challenge was registered after the runtime freeze, and the assistant passed **5/8**. It returned an irrelevant contact for an absent colleague’s deputy and did not understand conversational requests for P1 reassignment or a rollback checklist. These are material limits for unsupervised support. All 13 targeted development cases and five controls passed the full-stack checks. A successful local release gate therefore establishes a narrower claim than successful real-world assistance. [Original results](benchmarks/snapshots/initial-challenge.json) · [Fresh inputs and outcomes](benchmarks/snapshots/final-holdout-result.json)

### Startup latency and cost

Ten fresh local HTTP processes reached their first cited response in **158 ms median, 209 ms p95**, including startup and a local health probe. The p95 of 80 warm, sequential HTTP responses was **11 ms**. These measurements omit provider scheduling, region-to-device networking, image distribution and volume recovery. No measured Modal cold-start target or cloud invoice is available. [Raw HTTP measurements](results/http.json)

The Modal profile requests 0.125 CPU cores and 128 MiB memory, limits each container to 1 core and 256 MiB, and uses no GPU. A single container serves one input at a time. Minimum and buffer containers are zero; the idle setting is two seconds. Actual shutdown timing depends on Modal. This minimizes reserved idle compute while placing a ceiling on simultaneous work. A burst queues behind the active input. Stateful scale-out would require a transactional shared state service and load testing. [Profile](modal_app.py) · [Modal scaling](https://modal.com/docs/guide/scale)

| Price scenario | Gross compute for 1 active hour | 1 hour/day for 30 days |
|---|---:|---:|
| Billed at 0.125 core and 0.125 GiB | $0.0069 | $0.21 |
| Billed at 1 core and 0.25 GiB | $0.0492 | $1.47 |

The arithmetic uses $0.0000131 per core-second and $0.00000222 per GiB-second, before credits. These examples exclude storage, egress, image builds, extra billed time, taxes, other workloads and pricing changes. An idle-day credit balance, a two-second idle setting and a one-container limit each measure something different from the monthly net charge. For the requested zero out-of-pocket deployment, the workflow checks the target workspace and requires a dated owner confirmation of its provider-enforced $0 net spend limit. [Modal pricing](https://modal.com/pricing) · [Workspace budgets and spend limits](https://modal.com/docs/guide/budgets)

## Platform and developer checks

| Exercise | Observed outcome |
|---|---|
| Credential rotation, revocation, expiry, timers, duplicate delivery | Full broker and scheduler passed 5/5 paired cases. Reduced variants failed all five. |
| Migration, incremental sync and provider exit | Full path passed 4/4 cases, reduced path 1/4. The portable export retained the governance erasure record alongside the data. |
| MCP and A2A on actual transports | The MCP subprocess returned both expected tool results and also worked with an independent MCP client. The loopback A2A service matched the in-process result at all three severities. |
| Tenant quota | A budget of two admitted 2/8 simultaneous requests. With enforcement removed it admitted 8/8. |
| Scope of the original product study | Of 59 capability contracts, 2 meet the full local pilot criterion, 46 have working subsets, 1 remains design-only, and 10 are outside this implementation. All 20 infrastructure rows are individually accounted for. |

[Connector test inputs and results](results/connector-cases.json) · [Migration and exit examples](results/dataops-cases.md) · [MCP/A2A experiment](results/protocol-report.json) · [Governance cases](results/governance.json) · [Architecture coverage](COVERAGE.md)

## Running and reproducing the build

Use `./manage serve` to start the app and `./manage token` in a second terminal to retrieve its local credential. Edit `app.json` for an app-specific profile, and run `make verify` to repeat the tests, comparison panels and container smoke check. The release workflow uses a free standard GitHub runner for public repositories or an explicitly enabled existing self-hosted runner for a private repository. Test jobs have read-only repository access. Modal credentials are confined to the protected release job. [Developer quick start](README.md) · [CI/CD and free-account setup](OPERATIONS.md) · [Benchmark index](benchmarks/README.md)

Cloud acceptance still needs a protected target repo, a private Modal deployment credential, workspace-level spend enforcement, and a live test of first request, idle scale-down, restart recovery and actual net spend. Using the hosted app from a phone will then require the HTTPS endpoint and its scoped operator credential. The local reference environment does not contain a migrated personal Modal profile.
