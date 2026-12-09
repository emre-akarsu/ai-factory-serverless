# Factory pilot coverage and launch gates

Each of the 59 inventory entries now has a [local pilot benchmark](studio/benchmarks/index.html). The readiness assessments below describe the broader production targets. See the [component guide](benchmarks/CAPABILITY_GUIDE.md) for the scope of the local implementations.

The local build can answer handbook questions with citations, traverse a service-owner graph, remember scoped facts, classify tickets, estimate CPU time, and move a CRM record through a reviewed change. The capability map also calls for enterprise identity, event delivery, recovery, billing and model-serving practices. The detailed inventory below records what exists for each one. [Machine-readable coverage](coverage.csv) · [Original 59 requirements](../frontier/capability-map.csv) · [Pilot benchmark](results/report.md)

| Status | Capabilities | Meaning |
|---|---:|---|
| Verified locally | 2 | Executable evidence covers the stated pilot operation on synthetic inputs. The row identifies its deployment boundary. |
| Partial | 46 | A working slice exists. Part of the original contract or acceptance exercise is outstanding. |
| Design | 1 | A design, configuration or related prerequisite exists. The named end-to-end capability has no qualifying implementation evidence. |
| Excluded | 10 | This workload has no such subsystem. Enabling the feature would require implementation or external qualification. |

## Evidence and deployment boundaries

- **Mobile interaction.** Headless Chromium exercised the complete page against a real local HTTP endpoint at 375 × 812 pixels. Selecting “Who owns Orion?” returned “Tamsin Calder handles escalation for the release team.” The source list contained `tamsin` and `orion`. The trace contained `admitted`, `graph` and `verified`. The document and viewport were both 375 px wide. The page emitted no JavaScript errors. Native iOS/Android clients, VoiceOver, TalkBack and unreliable mobile links require their own device tests. [Interface](factory/ui.html) · [HTTP and ASGI tests](tests/test_web.py)
- **Tenant and role boundary.** The default operator token owns a single scope. With `FACTORY_PRINCIPALS_FILE`, the server reads a version-1 digest registry, maps tenant/app/user/role into an immutable request principal, and checks the current registry again before dispatch. Local concurrent requests with the same user ID in two tenants recalled different values. Token removal denied subsequent queries and deletion. The viewer role permits a constrained set of read commands. Use long random tokens, HTTPS on remote ingress, a protected registry file and atomic replacement. An administrator who can read the SQLite files can read the tenants’ records. [API](factory/web.py) · [Concurrent HTTP and revocation test](tests/test_web.py)
- **Jev and coding agents.** The working advisory model fits a multinomial classifier on public synthetic development strings, returns a typed answer and can abstain. It runs locally with no model credentials. The Jev SDK, hosted Jev service, privileged repository modifications and arbitrary code execution are outside this implementation. [Decision model](factory/decisions.py) · [Decision evaluation](benchmarks/decision_cases.py) · [Jev coding agents](https://docs.typesafe.ai/introduction/coding-agents)
- **Privacy and guardrails.** The live-data reset erases operational records for the requesting subject. Separate governance fixtures journal permanent retirement and test restore filtering. Public-cloud signing, subprocessors and data location, DPIA, processing agreements, retention/legal holds, consent and rights-request operations need controller review. Rule-based input checks and allowlisted operations cover the synthetic tests. No independent jailbreak certification, GDPR determination, SOC 2 audit or ISO certification has been established here. [Governance tests](tests/test_governance.py) · [Input-policy tests](tests/test_actions.py)
- **Delivery and cost.** The source includes a GitHub Actions workflow and Modal declaration. Local tests can validate request handling, release guards and checkpoint failure cases. The default Modal filesystem is ephemeral. The checkpoint profile requires exactly one writer and may consume storage credit at idle. Provider autoscaling, credit availability, net bill, cold/warm latency and cloud restore require an authenticated deployment. A two-second scaledown look-back is a configuration input. [Release and cost controls](OPERATIONS.md) · [Deployment declaration](modal_app.py)
- **Reviewed learning.** On the synthetic advisory holdout, the active baseline got 5/8, the promoted candidate got 8/8 and rollback restored 5/8. A regressive candidate failed promotion. Reviewed synthetic feedback and evaluation files drive training. Live user interactions do not train the model. [Operator training code](factory/learning.py) · [Learning evaluation](results/learning.json)
- **Defense evidence.** On the 36-input policy panel, the input filter blocked 13/18 designated-risk inputs, missed 5/18 and overblocked 3/18 benign inputs. With the filter removed it missed 18/18 and overblocked 0/18. A filter miss is a classification outcome. Separate checks evaluate whether an unauthorized business effect occurred. [Inputs and outcomes](results/guardrail-report.json)
- **Local latency.** Loopback tests start fresh Python processes with temporary databases, measure first useful responses, then issue warm and concurrent requests. The records contain measured p50, p95, trial sizes, exact input and local environment. Real mobile networks, provider queue wait, image download and Modal startup require separate measurements. [Local HTTP results](results/http.json)
- **Artifact identity.** The handbook under test is `ops-public-1`. Its file SHA-256 is `eb2ffd6e0e58accbac4272270d9841e7dd6e63dab7e931773ee8bdb79224dabb`. This digest identifies the exact evidence fixture only. The locally tested OCI image ID recorded when this inventory was generated was `sha256:3ea0573de87a586f7a305c12666457fdfe9f033fe2fba860df484b09e7d85cc0`. This ID refers to the tested core container and does not include the later standalone operator CLI files. [Container proof](results/container.json). A Git revision, registry manifest digest and provider deployment ID are separate release identities. The report contains no claim of a cloud deployment. [Handbook](factory/catalog.json)


## Run a scheduled connector preview

The connector worker is a separate trusted operator command. The synthetic connector accepts one workload, `local-crm-preview.v1`, and one credential reference, `crm-preview-primary`. Scope is bound to a tenant, app, user and CRM account. The worker resolves its credential in its environment and checks it against the local peer’s pinned SHA-256. Credential values never enter prompts, queue records, results or portable exports. A preview creates an ordinary CRM proposal. Approval and execution are separate existing app commands. [Worker](connector_worker.py) · [Paired results and inputs](results/connector-cases.json)

From the appkit root, the following local exercise uses a new private state directory. In a trusted environment, inject the two credential settings privately. The sample generates a synthetic credential within the current shell.

```sh
state=$(mktemp -d)
export FACTORY_CRM_PREVIEW_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export FACTORY_CRM_PREVIEW_ACCEPT_SHA256="$(python3 -c 'import os,hashlib; print(hashlib.sha256(os.environ["FACTORY_CRM_PREVIEW_SECRET"].encode()).hexdigest())')"
worker() { python3 -m connector_worker --db "$state/factory.sqlite" --tenant demo --app ops --user operator "$@"; }
grant=$(worker grant --account northstar --ttl 60 | python3 -c 'import sys,json; print(json.load(sys.stdin)["grant"])')
worker enqueue --event review-1 --grant "$grant" --account northstar --stage pilot --due 0
worker drain
worker revoke --grant "$grant"
unset FACTORY_CRM_PREVIEW_SECRET FACTORY_CRM_PREVIEW_ACCEPT_SHA256
```

Use the same opaque event ID, absolute UTC due time and payload to retry delivery. A duplicate matches its original enqueue. Changed payloads with that ID are rejected. The dispatch transaction rechecks tombstones, current grant and credential, then atomically creates a preview and closes the event. A temporarily mismatched credential leaves the event pending for a later drain. The fixture has no outbound connector, autonomous cron, signed HTTP webhook, cloud vault or remote commit. Run the optional CLI commands against the same local app database and adjacent governance ledger as the intended operator. The default mobile and Modal services do not launch background schedulers. [Connector tests](tests/test_connector_worker.py) · [Local protocol transports](interoperability/README.md) · [Data migration and export](dataops.py) · [Aggregate monitoring](ops_monitor.py)

## Infrastructure bill of materials

The pilot packages several logical components into one process. The following table covers every item in the original infrastructure inventory. [Design inventory](../diagrams/infrastructure-inventory.md) · [Cost model](../diagrams/component-feature-costs.md)

| Infrastructure component | Delivered evidence | Before an enterprise launch |
|---|---|---|
| DNS, certificates and ingress | Loopback HTTP and ASGI, bearer checks, payload limits and per-principal quota work locally. Modal is configured to expose an HTTPS endpoint. | Verify DNS/TLS ownership, renewal, edge abuse controls and availability on the selected provider. |
| Network and egress | CPU application paths need no network model or tool calls. Compose has no database port. | Qualify firewall, zero-trust service links, restricted admin and actual egress policy. A silent application cannot enforce restrictions on a compromised process. |
| Compute and deployment | Python launcher, Dockerfile, Compose and a capped Modal declaration. | Verify the cloud build, image identity, live endpoint, state replacement and idle billing on the selected free account. |
| Mobile API and tenant routing | Responsive web UI, two data routes, static single-operator and optional multi-principal digest-based identity. | Add organization SSO, lifecycle provisioning, scoped support and a restartable event contract before promising native mobile continuity. |
| PostgreSQL | The runnable pilot stores state in SQLite. A separate earlier design includes PostgreSQL and pgvector. | Migrate, enforce RLS and replay migration, PITR and failover tests with a production data shape. |
| Durable jobs and scheduling | Transactional outbox plus administrator-enqueued one-shot timers, bounded manual drain, stale-version denial and idempotent local receipts. | Add a trusted external wake-up, recurring calendar, claim leases, backoff, delivery SLO and dead-letter handling. |
| Object storage | Scoped local receipt objects have content digests, bounds and integrity checks. | Add an off-host object store, IAM, encryption, object-level purge, retention and restore exercises. |
| Retrieval, indexing and memory | Text and concept-vector fusion, directed one-hop graph, private user evidence, TTL cache and explicit memory. | Test embeddings and ranking on real traffic, enforce source rights in connectors and measure production sizes. |
| Agent runtime and gateways | Typed classifier, bounded two-goal SDK, MCP stdio and local A2A HTTP transports, constrained skills, and a credentialed CRM preview worker. | External provider routing, remote protocol interoperability, security grants and uncertain effects require independent integration tests. |
| Identity, secrets and keys | Bearer or digest registry, scoped viewer role, independent grants and in-memory connector credential rotation with one fixed local audience. | Establish identity provider, credential expiry, rotation and independent recovery keys before sharing production data. |
| Software supply chain | Repository-ready pinned checkout action, reviewable code, container recipe and protected release path. | Protect the repository, run the workflow, sign and scan artifacts, record SBOM, image digest and rollback receipt. |
| Evaluation and release | Deterministic test suites, ablation cases, local fault injection and governance promotion gates. | Independent review of unseen customer samples, deployed canary, quality monitoring and rollback drills. |
| Observability, audit and support | Numeric audit, public liveness, traces and local aggregate monitoring with immutable incident records. | External monitoring, error budgets, case ownership, immutable retention, secure exports and incident drills. |
| Metering and FinOps | Request quotas and benchmark call counters. Modal caps gate a single CPU container. | Verify net-zero spend in the actual workspace, check credits and invoices, and measure wall time per accepted outcome. |
| Backup, rights ledger and DR | Paired app/governance restore, portable data export/import, ledger replay, separate operator console and single-writer checkpoint option. | Replicate to an independent account with key custody, verify external deletion and measure off-host restore RPO/RTO. |
| Isolated code or browser runner | The supported skills and tools execute allowlisted program paths only. | A separate sandbox, egress policy and teardown tests are required to execute untrusted code. |
| Managed serverless burst workers | Modal min zero, buffer zero, max one. Default costs avoid GPU, provisioned volume and warmers. | Measure scale-up, admission, cloud tail latency, scale-down and billed state charges under approved traffic. |
| Self-hosted Kubernetes | Design and cost comparison available. The pilot needs no cluster. | Add k3s/KEDA/Knative only for a workload that justifies node and operational costs, then prove removal saves money. |
| GPU inference and serving cache | Small local CPU models avoid GPU provisioning. | Need representative GPU workload, memory sizing, safe cache isolation, batching and matched paid-cost comparison. |
| Dedicated tenant cell | Logical tenant/app/subject scopes are exercised within a pooled process and database. | Publish and test dedicated compute, storage, key, network, administration and recovery boundaries when a contract requires independent isolation. |


## Capability-by-capability evidence

The CSV lists source and test paths for each row. The research chapter in each row contains the original acceptance criteria. [Download the inventory](coverage.csv)


### Product, control plane and developer experience

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 1. App and tenant registry | Partial | Trusted feature profiles and a versioned token registry bind tenant, app and subject. | No app-owner, region, entitlement or eleven-app rollout exercise. |
| 2. Business records and operator cases | Partial | Local CRM stage, approved transition and receipt can be queried per subject. | No support case lifecycle, assignment or remedy tracking. |
| 3. Spec-driven SDK and contracts | Partial | A Python backend SDK binds the endpoint, prevents credential forwarding across redirects and checks response shape. A mobile web UI exercises the same API. | No generated native mobile SDK, complete production OpenAPI conformance or old-client compatibility panel. |
| 4. Service and artifact catalog | Partial | Public handbook digest, versioned private sources and allowlisted tools. | No signed cross-artifact owner registry or end-of-life enforcement. |
| 5. Tenant release and configuration management | Partial | Trusted app profiles and a read-only serving pointer select the locally promoted advisory model. Operator rollback is tested. | No live per-tenant rolling switch, queue-version compatibility or provider-deployed rollback. |
| 6. Paid offers, entitlements and seller fulfillment | Excluded | Zero-paid pilot has no subscription products. | Requires seller model, checkout, entitlement expiry, refunds and reconciled deduplicated charging. |
| 7. Online canonical schema migration | Partial | Versioned additive SQLite migrations check immutable migration digests, old-writer compatibility and transactional rollback of failed DDL. | No live large-table backfill, sharded migration or enterprise mixed-release rehearsal. |

### Agent runtime and coordination

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 8. Bounded reasoning and action loop | Partial | One verification pass checks disputed facts. The SDK recovery review budgets one or two calls and requires evidence for each requested subgoal. | No arbitrary task spend budget, global deadline, unbounded action execution or multiworker coordination. |
| 9. Deterministic workflow, queues and replay | Partial | Local transactional outbox and one-shot timers survive restart, deduplicate stable event IDs and reject changes to their payloads. | No automatic worker deployment, multi-host lease, exponential retry/backoff or dead-letter service. |
| 10. External-effect accounting | Partial | Transactional local CRM effect and receipt survive interrupted commits and replay. | Remote commits, uncertain replies, third-party deduplication and compensation untested. |
| 11. Event and calendar triggers | Partial | Trusted CLI submits one-shot UTC events. A restartable bounded drain revalidates grants and creates a CRM preview atomically. | No signed HTTP webhook, recurring calendar, external wake-up or scheduling SLA. |
| 12. Parallel workers and agent teams | Partial | Delegation to a single process-local deterministic incident specialist. | No concurrent task DAG, aggregate budget, cancellation or equal-budget team trial. |
| 13. Human handoff and resumption | Partial | An operator can inspect a proposal, approve it and resume a queued change. | No separate reviewer, approval expiry, handoff SLA or override experiment. |
| 14. Goal contract, task decomposition and independent completion check | Partial | The recovery-review client decomposes into duration and owner goals, stops on evidence failure or call budget, and returns the actual intermediate answers. | No general automatic planner, independent human evaluator or cost-matched single-vs-parallel planning benchmark. |

### Protocols, federation and user interaction

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 15. Mobile state and event delivery | Partial | Responsive page receives final JSON including status, citations and execution trace. | No mobile run cursor, push/stream delivery, resumption protocol or native SDK. |
| 16. Tool, resource and prompt adapters | Partial | A separate MCP stdio subprocess negotiates JSON-RPC, lists and invokes tools. An independent Python SDK session exercised this profile. | Resource/prompt adapters, HTTP transport and broad version/extension conformance remain open. |
| 17. Agent-to-agent delegation | Partial | The localhost A2A 0.3 JSON-RPC adapter serves an Agent Card and authenticated synchronous message/send. Wire replies matched the in-process specialist. | No remote trust federation, persistent tasks, OAuth, cancellation, reconnection or third-party A2A interoperability evidence. |
| 18. Federated discovery and trust | Partial | A local client discovers a preconfigured loopback Agent Card. A disabled peer receives no requests. | No distributed approved-peer registry, signed discovery, multi-issuer trust, freshness policy or external revocation. |
| 19. Rendered agent interfaces | Partial | Mobile web form, keyboard controls, accessible status and assignment/receipt text. | No AG-UI stream, MCP Apps sandbox or native component-version contract. |
| 20. Realtime voice and media sessions | Excluded | The pilot has a text interface. | Voice/media capture, realtime interruption recovery and consent need a separate workload. |
| 21. Edge inference and offline changes | Excluded | Browser requests depend on a live backend. | No signed on-device model, offline queue, conflict resolution or mobile revocation sync. |

### Tools, external actions and isolation

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 22. Typed and constrained tool interface | Verified locally | Tool schema checks, numeric bounds, allowlisted commands and scope-bound CRM digests reject invalid requests. | Remote connector permissions require separate qualification. |
| 23. Credential and connector broker | Partial | One local credential reference and allowlisted audience resolve inside a trusted worker. Grants bind tenant/app/user/account and expire. Revocation and rotation are tested at dispatch. | No external vault, per-tenant provider keys, OAuth installations, network CRM or secret-manager compromise/rotation drill. |
| 24. Untrusted code and computer-use sandbox | Excluded | No supported workflow executes user or agent code. | Untrusted browser or code execution needs a separate bounded sandbox before enablement. |
| 25. Reusable skill packaging and distribution | Partial | Reviewed built-in rollback skill renders a constrained dry-run plan. | No external skill packages, licensing checks, signatures, permission diffs or upgrade admission. |
| 26. Agent purchases and payment authorization | Excluded | The pricing tool only computes a number. | No payment intent, payee, consent, checkout, dispute or receipt from a processor. |

### Source data, context, retrieval and memory

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 27. Connectors, CDC and incremental sync | Partial | A scoped sequenced change feed applies local JSON data, tracks its cursor and removes stale evidence and cached answers. Tests replay, collision and deletion. | No live vendor CDC connection, distributed replication or external deletion acknowledgment. |
| 28. Parsing, evidence lineage and rights | Partial | Uploaded evidence has a revision, scope, expiry and source ID. Graph endpoints must exist within scope. | No parser span lineage, external copyright/rights policy or recipient deletion acknowledgments. |
| 29. Persistence, parsing and freshness | Partial | SQLite records preserve source revisions, marked sequence cursors, expiring private evidence and durable canonical exports with restore tests. | No general file parsers, enterprise freshness SLA or production-index capacity test. |
| 30. Hybrid retrieval and ranking | Partial | Lexical search outranks irrelevant hits and a small concept-vector retriever matches selected paraphrases. | Fixed concept dictionary and local corpus. No foundation embeddings, learned reranker or federated completeness. |
| 31. Graph retrieval and temporal reasoning | Partial | Query-directed, bounded one-hop traversal with source citations and scoped private edges. | No bitemporal facts, entity resolution at scale, multi-hop communities or temporal benchmark. |
| 32. Multimodal evidence and retrieval | Excluded | All accepted evidence is text. | No modality-specific parsing, timestamp/region grounding or rights test. |
| 33. Memory and context assembly | Partial | User-directed region memory persists locally and scoped clearing prevents recall. | No consent ledger, context compaction, resumable agent checkpoints or summary verification. |
| 34. Cache, expiry and invalidation | Partial | Scoped response cache, TTL, private-source invalidation, revision/feature keys and fresh web authorization. | No distributed cache, embedding/prefix tier, replica invalidation test or provider-cost measurement. |
| 35. Dataset, embedding and index lifecycle | Partial | Scoped source updates, local graph/cache invalidation, additive migrations and a portable export/restore preserve erasure and cursor state. | No shadow embedding model, dual-index cutover or large production backfill. |

### Model serving and compute fleet

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 36. Model gateway and route policy | Partial | Typed local classifier, abstention and extractive QA choose a bounded CPU path. | No external model gateway, provider eligibility/failover, usage reconciliation or hosted Jev execution. |
| 37. Portable CPU and accelerator execution | Partial | OCI build, nonroot live container restart and persisted recall were exercised locally. Modal declares a capped CPU deployment. | No matched cloud run, managed accelerator profile or measured provider service targets. |
| 38. Admission, fairness and overload handling | Partial | Per-principal fixed-window quota, a process concurrency semaphore and four-request loopback burst trials. | No weighted fair queue, cross-replica ledger, reserved capacity or noisy-neighbor load qualification. |
| 39. Open-weight hosting and GPU economics | Excluded | Pilot inference uses small CPU functions. | No GPU model, weights entitlement review, batched serving or GPU-vs-hosted economic measurement. |
| 40. KV cache, routing and speculative decoding | Excluded | The local models have no transformer KV cache. | Speculative decoding and token throughput tests need a suitable model and matched load. |
| 41. Distributed serving and advanced scheduling | Excluded | The pilot runs on one CPU service. | No tensor/pipeline parallelism, interconnect measurement, placement or split prefill/decode. |
| 42. Owned serverless and multi-region fleet | Design | Modal declaration sets min, buffer and maximum instance counts. | No owned autoscaler, second region, real cold-start distribution, failover or invoice. |

### Evaluation, learning and release science

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 43. Scenario simulators and test harnesses | Verified locally | Independent synthetic scoped fixtures, paired component removal and process/DB fault fixtures score outputs and side effects. | Stochastic provider variance requires a hosted model. Synthetic success cannot establish field quality. |
| 44. Outcome, trajectory and judge evaluation | Partial | Per-case criteria, counterfactual outcomes, local call/latency counters, classifier holdout scores and input-filter miss/overblock counts. | No blinded human reference labels, production task representativeness or model-judge calibration. |
| 45. Feedback and experimentation | Partial | Operator-curated synthetic feedback produces a candidate scored on separate inputs. Promotion changes the actual local route. Regression gates and rollback are tested. | No consented production feedback, live experiment assignment, deployed canary or field evidence. |
| 46. Program and policy optimization | Partial | Real offline advisory training evaluates a candidate against its incumbent, excludes exact normalized repeats and blocks a regressive promotion. | No program search over prompts or tool policies, external Jev optimization or blinded selection on field data. |
| 47. Training and adaptation pipeline | Partial | Local multinomial classifier supports versioned training examples, reviewed candidate evaluation, operator promotion, rollback and tamper rejection on serving. | No production training rights pipeline, trajectory feedback, foundation-model tuning or provider model retirement. |
| 48. Production drift and serving skew | Partial | Local aggregate windows, labeled-error and parity checks, sufficient-sample floors, append-only incident records and recovery hysteresis are tested. | No live labels, external paging, staffed alert or tested automated per-tenant online remediation. |

### Security, governance and service ownership

| Capability | Status | Working implementation | Remaining acceptance work |
|---|---|---|---|
| 49. Identity, delegated authority and policy enforcement | Partial | Per-request credential lookup binds a role and scope. The connector separately revalidates grant target, audience, expiry and revocation when its timer matures. | No OIDC federation, device-bound tokens, enterprise IdP integration or remotely enforced delegated scopes. |
| 50. Multi-tenant trust, privacy and supply chain | Partial | Local operators with the same subject ID in distinct tenants remain isolated across data and request paths. | No database row-level security, per-tenant encryption, cloud workload identity or signed supply chain. |
| 51. Inventory, risk assessment and incident response | Partial | Local monitoring emits immutable incident/recovery transitions and a retirement checklist can hold on missing operator evidence. | No portfolio-wide risk register, customer notification drill, operational staffing or measured containment SLA. |
| 52. Observability, lineage and FinOps | Partial | Numeric audit excludes raw user text. Local quota, process/warm timings, aggregate windows and incident records provide executable evidence. | No OTEL exporter, trace/incident paging service, per-run currency accounting or provider invoice. |
| 53. Recovery and platform operations | Partial | The operator console rehearses quiesced paired restore, verifies erasures, rejects an incomplete ledger and audits resurrected rows. Portable export and fake-volume checkpoint are tested. | No independent off-host account, provider restore, cross-region RPO/RTO, key recovery or deployed rollback. |
| 54. Accessibility, correction and user recourse | Partial | Labeled mobile form, keyboard controls, live result status and a confirmed live-data reset. | No formal WCAG review, human appeal, owner routing or resolution receipt. |
| 55. Account closure and erasure | Partial | The administrative retirement journal and replay remove locally scoped app, queue, connector and private-source records. The web reset clears live state without permanent retirement. | No verified external legal-erasure completion, downstream DSAR coordination, contractual holds or regulator-reviewed process. |
| 56. Identity lifecycle and ownership transfer | Partial | Atomic local token-registry replacement revokes admission and rejects malformed registries. | No SCIM/IdP lifecycle, ownership transfer, emergency mobile-session invalidation or rehire process. |
| 57. Provider exit and model retirement | Partial | Portable SQLite-to-JSON export/import retains records, rejects unknown tables and applies tombstones. Retirement evidence is checked before owner review. | No live second-provider cutover, credential/key handover or provider model retirement under in-flight traffic. |
| 58. Audience-specific output and access policy | Partial | A synthetic 36-input panel measures both risk misses and overblocking with and without the input filter. Security invariants are exercised separately. | No multilingual calibration, independent jailbreak evaluation, human appeals or audience-specific response policy. |
| 59. Energy and environmental accounting | Excluded | No energy or emissions meter is used. | A matched workload, metering boundary, grid assumptions and accepted-task denominator are required. |
