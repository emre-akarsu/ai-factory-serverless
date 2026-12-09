# App developer guide to the 59 capability benchmarks

Use this guide to choose a component, call its local API and identify the next test your deployment needs. The numbered rows match the component pages on the [benchmark dashboard](../studio/benchmarks/index.html). A row describes the part that ran. Several rows share one runtime or database, so the inventory is also usable on one development machine.

## Focused component studies

The [GraphRAG lineage benchmark](../studio/benchmarks/lineage.html) follows typed relationships back to scoped, versioned evidence. The [short-term](../studio/benchmarks/short-memory.html) and [episodic](../studio/benchmarks/episodic-memory.html) memory reports measure separate persistence and retrieval contracts. The [swarm study](../studio/benchmarks/swarm.html) compares serial and parallel readers with the same sources and a reader with restricted evidence access. [Framework research and architecture](../docs/SWARM_DESIGN.md)

## Run the inventory

From the application root (the directory containing `lab_control.py`), use Python 3.11 or later. The inventory uses temporary databases, synthetic identities and local child processes. Five worker processes can execute the five suites concurrently. Use `--jobs 1` on a memory-constrained host.

```sh
python -m benchmarks.capabilities --jobs 5 --output results
python -m benchmarks.dashboard
```

The first command writes `results/capabilities.json`. The second reads the inventory **and** the other benchmark JSON files in `results/` and builds `studio/benchmarks/index.html`. Use the checked-in panel evidence or regenerate those panels following the [benchmark instructions](README.md). Each capability page records the input, expected outcome, actual outcome and method. With/without comparisons are available where a paired experiment ran. A validation case such as rejecting an expired grant measures enforcement on that input. It does not estimate how much the grant improves app quality. Observational quality misses can appear even when the inventory command exits successfully.

## Use the local APIs

Each example is independent. Run it from the application root in a trusted backend or developer process. Obtain authenticated tenant, app and subject identity at your API boundary before calling a scoped operation. The example principals and keys are temporary fixtures.

### Control and workflows

Use `ControlPlane` for local registration, release selection, review and entitlements. The tenant and application form the scope. In a persistent service, provision and retain the catalog signing key independently of the SQLite file.

```python
from pathlib import Path
from secrets import token_bytes
from tempfile import TemporaryDirectory

from lab_control import ControlPlane

with TemporaryDirectory() as work:
    registry = ControlPlane(Path(work) / "control.db", token_bytes(32))
    scope = ("acme", "assistant")
    registry.register(scope, "alice", "eu")
    assert registry.registration(scope)["owner"] == "alice"
```

### Interaction and tools

`bounded_program` evaluates an allowlisted integer instruction list. It can be exposed as a calculator after authenticating the caller. Other APIs in this module include `MobileState` for cursor and note persistence, `CapabilitySession` for protocol dispatch and `PcmSession` for bounded audio framing.

```python
from lab_interaction import bounded_program

product = bounded_program([["push", 4], ["push", 5], "mul"], budget=3)
assert product == 20
```

### Knowledge and retrieval

Use `parse_passages` when you have an authorized UTF-8 source and need reproducible citation spans. Keep the original bytes for citation verification. `historical_neighbors` answers time-sensitive single-edge questions and `IndexReleases` manages local index versions.

```python
from lab_knowledge import parse_passages

raw = "Café\r\nReview on Friday.\n".encode("utf-8")
passages = parse_passages("release.txt", raw, permitted=True)
p = passages[1]
assert p.line == 2 and raw[p.start:p.end].decode() == "Review on Friday."
```

### Compute and serving

`generate` returns output tokens and the number of key/value projections performed. Use a matched prompt and generation length to compare implementations. The fixture vocabulary has four tokens. `Cell` and `Router` can run the same computation in a local child process.

```python
from lab_compute import generate

prompt = ["query", "evidence"]
cached, reused_work = generate(prompt, 6, reuse=True)
rebuilt, full_work = generate(prompt, 6, reuse=False)
assert cached == rebuilt and reused_work < full_work
```

### Governance and operations

`AssuranceBook` persists membership, delegated grants, incidents, usage and appeals. `Principal` carries claims supplied by a trusted adapter. Use `bootstrap` when provisioning a new workspace. The caller supplies the clock in the delegation methods.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from factory.web import Principal
from lab_assurance import AssuranceBook

with TemporaryDirectory() as work:
    book = AssuranceBook(Path(work) / "authority.db")
    owner = Principal("acme", "assistant", "alice", "operator")
    member = Principal("acme", "assistant", "sam", "viewer")
    book.bootstrap(owner.tenant, owner.app, owner.user)
    book.enroll(owner, member.user)
    grant = book.delegate(owner, member.user, "records", "read", "T1", 8, 100)
    assert book.authorized(member, grant, "records", "read", "T1", 107)
    assert not book.authorized(member, grant, "records", "read", "T1", 108)
```

## Deployment and measurement boundaries

| Environment | What ran or is packaged | What requires a separate deployment or measurement |
|---|---|---|
| Local Python | Five suites exercise APIs, SQLite state and CPU processes. The application includes a separate HTTP service and protocol adapters. | Mount durable storage for a retained deployment. The examples use temporary files. An app developer must wire any selected lab functions into authenticated handlers. |
| Local Docker | The recorded container smoke ran the web service as UID 65532, restarted it and retrieved a saved preference. | Test the precise image, volume, authentication and features your app ships. The smoke covered a subset of the inventory. [Container result](../results/container.json) |
| Modal | The recorded live smoke called the private compute estimator four times. The post-validation snapshot reported zero active tasks. | There is a separate ASGI pilot definition in `modal_app.py`. Its image bundles `factory` and `interoperability`. Adding a lab capability requires packaging its module and dependencies, exposing the desired route and testing provider-side storage and concurrency. Verify cold latency, billed duration and workspace spend with actual usage. [Live estimator result](../results/modal-estimator-live.json) |
| Self-hosted VM or Kubernetes | The single-host tests model local process placement, restart, replay and access checks. | Validate tenancy, secret delivery, quotas, fencing, ingress, failure domains, off-host restore and provider billing on the real cluster. An idle app process on a running VM can still incur VM charges. |

The finite tests below give engineers regression checks. GDPR accountability, data residency, supplier contracts, device trust and operational readiness require deployment-specific evidence. The cost and carbon models accept assumed rates. A monthly budget requires enforcement and reconciliation at the account that receives the bill.

## Index of exercised capabilities

### 01–14 · Control plane and agent execution

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 01 | Tenant registry | Owner and region lookup across eleven app names in each of two tenants. | Authenticate provisioning and demonstrate physical residency. |
| 02 | Operator cases | Persist a case, assign a reviewer, approve it and record the remedy. | Integrate the support desk and verify delivery of notifications. |
| 03 | Spec-driven contracts | Authenticated in-process API dispatch accepts valid requests and checks response fields and rejection paths. | Generate native clients and test remote transport and old clients against the published specification. |
| 04 | Artifact catalog | A local HMAC authenticates a scope-bound immutable manifest and retired releases can be rejected. | Test independent signing authorities, key rotation and external artifact provenance. |
| 05 | Tenant releases | Switch the active feature manifest, serve requests and roll back with tenant isolation. | Check compatibility with queued jobs and propagation among serving replicas. |
| 06 | Entitlements | Synthetic order fulfillment, replay, refund and expiry change entitlement locally. | Integrate processor callbacks, seller settlement, reconciliation and tax treatment. |
| 07 | Schema migration | Apply additive SQLite DDL with old-client writes and failure handling. | Rehearse production-size backfills, locks and live mixed-version traffic. |
| 08 | Bounded reasoning | Enabling the verification pass changes the handling of disputed fixture evidence. | Evaluate additional tasks, model quality, deadlines and spend budgets. |
| 09 | Queue and replay | Reopen a local transactional job queue and observe replay behavior. | Verify distributed leases, broker availability and retry policy under failure. |
| 10 | External effects | Interrupt the local CRM transaction and replay the effect and receipt. | Reconcile remote side effects after an ambiguous response from the actual recipient. |
| 11 | Event triggers | A one-shot UTC event becomes eligible on a controlled clock and drains once. | Verify hosted wake-up latency, recurrence and webhook authentication. |
| 12 | Agent teams | Independent trusted tasks rendezvous in local threads before a dependent task joins citations. | Measure equal-budget latency and quality with distributed workers and real models. |
| 13 | Human handoff | An assigned reviewer can resume a paused case while self-approval is denied. | Authenticate reviewers externally and verify notification and response times. |
| 14 | Goal completion | A two-subgoal recovery plan checks duration and owner evidence with a fixed acceptance rubric. | Test general planning and independently judged outcomes on new objectives. |

### 15–26 · Protocols, interaction and tools

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 15 | Mobile state | A durable scoped cursor resumes a paged event stream after reopening SQLite. | Test native clients, push delivery and reconnection over mobile networks. |
| 16 | MCP adapters | An in-process session negotiates and serves one prompt and one resource. Separate wire cases cover stdio tools. | Exercise prompts and resources with third-party clients over the deployed transport. |
| 17 | A2A | Synchronous triage through the JSON-RPC handler. Separate wire tests cover loopback HTTP and authentication. | Exercise peer interoperability, durable tasks, cancellation and reconnection. |
| 18 | Peer trust | Validate a locally signed card against a known issuer, origin, expiry and revocation. | Operate discovery, public-key distribution and revocation across trust domains. |
| 19 | Agent UI | Render escaped versioned HTML cards and reject unsupported schemas. | Verify interactive extensions, embedding policy and real-device accessibility. |
| 20 | Media sessions | Process synthetic mono 16 kHz PCM16 in 20 ms frames with consent, ordering and interruption checks. | Measure microphone-to-response latency, codec and transport behavior, ASR and consent withdrawal on devices. |
| 21 | Offline changes | Run a local ticket classifier and replay a versioned note edit with conflict detection. | Test a mobile build, model update authenticity, offline identity and conflict resolution UX. |
| 22 | Typed tools | A JSON-RPC cost tool validates bounded typed input. | Validate independently deployed connector schemas and remote grants. |
| 23 | Credential broker | Issue a scoped grant and revalidate it before sending a dry-run event to a synthetic CRM. | Integrate a vault, tenant-specific OAuth, secret rotation and the actual CRM. |
| 24 | Bounded execution | A closed arithmetic interpreter restricts instructions, steps and values. | General-purpose code and computer use need a separately isolated execution service and validation. |
| 25 | Skill packaging | A content-pinned manifest admits one reviewed built-in rollback planner. | Establish publisher trust, permission-change admission and external distribution. |
| 26 | Purchase authorization | Bind synthetic approval to subject, nonce, payee, amount and expiry, then exercise replay. | Integrate customer consent, payment processing, settlement and dispute handling. |

### 27–35 · Knowledge and context

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 27 | Incremental ingestion | Apply, replay and delete a sequenced local change batch, including a gap case. | Connect an upstream change feed and measure lag and recovery. |
| 28 | Parsing and rights | Extract UTF-8 lines with content digests and verified byte spans. Respect a caller-supplied indexing permission. | Integrate rights decisions from source systems and validate additional formats. |
| 29 | Persistence and freshness | Reopen private data and check its availability on both sides of a 30-day expiry boundary. | Verify unattended deletion, backup retention and distributed freshness. |
| 30 | Hybrid ranking | Measure top result and abstention for fixture paraphrases against lexical retrieval. | Inspect observed misses. Estimate recall and false positives on independently labeled app data. |
| 31 | Temporal graph retrieval | Traverse a single authorized edge with separate valid-time and recorded-time cutoffs, including a correction. | Test multi-hop entity resolution, graph authorization and scale. |
| 32 | Multimodal retrieval | Ground a three-color query in a quadrant of a synthetic RGB image and use captions to break ties. | Benchmark OCR, open-domain images and multimodal model quality on real media. |
| 33 | Memory | Save, read and clear an explicit subject-scoped preference, including an adjacent-subject read. | Test task-specific retention, summarization and consent over long histories. |
| 34 | Caching | Compare repeated requests across subjects, and observe invalidation after corpus mutation. | Test shared-cache coherence across processes, tenant load and production savings. |
| 35 | Index releases | Stage immutable corpus/ranker snapshots and switch an active SQLite pointer with stale-write checks. | Measure vector-store backfill, migration time and indexed serving at scale. |

### 36–42 · Serving infrastructure

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 36 | Model routing | Tenant placement policy directs requests to eligible local child processes. | Exercise several real providers, identity propagation, cost and regional constraints. |
| 37 | CPU/accelerator execution | Compare a direct CPU reference with the recorded backend and test explicit fallback policy. Check the case's `matched_backend` field for actual hardware. | Repeat on target accelerator, driver and model combinations with matched outputs. |
| 38 | Admission and fairness | Test bounded queue admission and round-robin dispatch across tenants. | Measure tail latency, overload behavior and fairness across provider replicas. |
| 39 | Model hosting economics | Time CPU decodes of a directly inspectable, four-token attention model and apply assumed tariffs. | Measure useful output per billed dollar for the selected model and GPU. |
| 40 | Decode optimizations | Cached key/value projections preserve greedy output, and a serial verifier accepts or corrects drafted tokens. | Test actual batched speculative decoding, KV memory pressure and throughput. |
| 41 | Split serving | Serialize prefill state to another CPU process and place four jobs across two workers. | Measure cross-node transfer, network partitions and accelerator scheduling. |
| 42 | Serverless lifecycle | Kill a worker, recover on an eligible local cell, reclaim an idle process using an injected clock and start it again. | Measure hosted cold-start percentiles and validate failover across independent regions. |

### 43–48 · Evaluation and learning

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 43 | Scenario replay | Two graph configurations receive the same deterministic scenario and fresh state. | Add representative workloads, cost matching and model variability. |
| 44 | Outcome evaluation | Score a genuine response and deliberately degraded versions on outcome, citation and trajectory criteria. | Calibrate the rubric against blinded independent human judgments. |
| 45 | Experiment allocation | Stable tenant-scoped bucketing honors consent before assigning a candidate. | Collect exposure and outcomes, analyze power and estimate treatment effects. |
| 46 | Policy selection | Select between two retrieval policies using development labels and score a held-out paraphrase. | Expand independent holdouts and evaluate costs and generalization across apps. |
| 47 | Learning and release | Train on six curated examples, gate on eight fixtures, serve the promoted model, reject a regression and roll back. | Use consented feedback and a separate final test set. The eight gate fixtures are reused for serving replay. |
| 48 | Drift monitoring | Evaluate a sample floor and Wilson interval with controlled mismatch counts. | Capture production reference and serving samples and measure detection delay and false alerts. |

### 49–59 · Assurance, recovery and operations

| ID | Capability | Local evidence | Further qualification |
|---:|---|---|---|
| 49 | Delegated authority | Enforce subject, audience, action, resource, membership and expiry for a local grant. | Bind incoming claims to an identity provider and test external token revocation. |
| 50 | Release integrity | Verify a tenant-bound shared-secret signature of a versioned artifact inventory and its content digests. | Establish independent build provenance, key custody, data isolation and privacy evidence. |
| 51 | Incident management | Combine asset impact and likelihood, assign a responder and restrict resolution. | Test actual paging, escalation, customer communication and response times. |
| 52 | Cost and trace attribution | Deduplicate metered events, retain parent identifiers and apply synthetic integer micro-USD rates. | Reconcile invoices, trace sampling and tenant allocations with a provider. |
| 53 | Disaster recovery | Back up and restore local application and governance data with journaled erasure. | Rehearse off-host restoration with independent credentials and measure RPO/RTO. |
| 54 | Recourse | Record an appeal and authorized resolution and return a stable receipt. | Apply remedies upstream and test the user journey with assistive technologies. |
| 55 | Account erasure | Retire a scoped local identity and propagate erasure to the governance and store layers. | Coordinate writes during cleanup, verify backup expiry and confirm deletion with subprocessors. |
| 56 | Ownership transfer | Compare-and-set ownership changes and grant epochs control subsequent ledger access. | Integrate identity lifecycle provisioning and revoke externally issued sessions. |
| 57 | Provider exit | Restore the portable app format locally and evaluate retirement evidence for routes. | Migrate separate ledgers and secrets, restore at another host and verify provider-side termination. |
| 58 | Audience policy | Render exact field projections for authorized appeal readers and deny other reads. | Test free-text disclosure, generated responses and inference from joined records. |
| 59 | Energy accounting | Convert measured local elapsed time to scenarios using assumed power, overhead and grid intensity. | Collect device or provider energy telemetry, regional intensity and utilization for real workloads. |
