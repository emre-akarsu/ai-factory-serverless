# Reproducing the evidence

Run `make verify` to execute every panel, the unit suite, and the Docker restart test, then regenerate the [interactive reports](../studio/benchmarks/index.html). The [capability guide](CAPABILITY_GUIDE.md) maps all 59 entries to their APIs, comparison scope and remaining production qualifications.

From the application root, run selected panels below with Python 3.11 or later. The engine benchmark creates a clean SQLite database for each configuration, case and repetition. Inputs are synthetic. The HTTP experiment uses loopback sockets.

```bash
python -m benchmarks.run --output results
python -m benchmarks.decision_cases --output results
python -m benchmarks.library_cases --output results
python -m benchmarks.platform_cases --output results
python -m benchmarks.governance_cases --output results
python -m benchmarks.checkpoint_cases --output results
python -m benchmarks.learning_cases --output results
python -m benchmarks.guardrail_cases --output results
python -m benchmarks.http_cases --output results
python -m benchmarks.monitor_cases --output results
python -m benchmarks.protocol_cases --output results
python -m benchmarks.dataops_cases --output results
python -m benchmarks.connector_cases --output results
python -m benchmarks.estimator_cases --output results
python -m benchmarks.pilot_cases --output results
python -m benchmarks.capabilities --output results
python -m benchmarks.container_smoke --output results
python -m benchmarks.dashboard
```

| Question | Experiment and evidence |
|---|---|
| Which outcomes change when an app feature is switched off? | [Paired report](../results/report.md), [cases with exact prompts and expected outcomes](cases.json), [per-request trial log](../results/runs.json) |
| How did development feedback affect results? | [Pre-fix challenge and observed responses](snapshots/initial-challenge.json), [fresh final prompts and checks registered before their first run](snapshots/final-holdout-registration.json), [the original observed answers](snapshots/final-holdout-result.json) |
| What does local training or a change of router contribute? | [Ticket classifier compared with literal routing](../results/decision-report.json), [learning and promotion cases](../results/learning.json) |
| Which private retrieval queries work? | [Document and relation cases](../results/library-report.json) |
| How does the input filter trade off misses and false alarms? | [Guardrail results and multi-turn controls](../results/guardrail-report.json) |
| What fails without approvals, durable state or recovery controls? | [Queue, CRM and receipt experiments](../results/platform-cases.md), [quotas, restore erasure and release gates](../results/governance.json) |
| What survives a cold container restart or an interrupted checkpoint? | [Checkpoint durability and fault injection](../results/checkpoint-cases.md) |
| Which operational incidents were detected or missed? | [Drift, serving skew, false alerts, recovery and retirement](../results/monitor.md), [sanitized input counts and all monitor outputs](../results/monitor.json) |
| How fast is the local HTTP path? | [Fresh-process, warm-request and burst timings](../results/http.json) |

**How to read the ablations.** A citation-only change affects auditability. A cache hit can avoid local inference work while preserving the answer. The guardrail case measures explicit blocking. The unanswerable case measures evidence discipline. Read the observable outcomes and the exact pass criterion before interpreting a change as improved answer quality. A graph answer can also depend on base retrieval, so a single-feature removal estimates its marginal effect with the rest enabled.

**Replications.** Repeating a fixed deterministic prompt five times yields five latency measurements and one distinct language example. The thirteen configurations share the same inputs, but each sees independent state. Repeating this suite on later versions makes the final challenge a regression set. Brand-new prompts should be registered before examining model outputs when estimating generalization again.


## Running the operator monitor

Run one scan per completed window against the runtime database or its consistent SQLite backup, using a separate private ledger on persistent local storage. The baseline and current windows have equal duration in UTC Unix seconds. The first scan freezes the aggregate baseline within one ledger. For example, this command compares hours ending at 10:00 and 12:00 UTC on 1 January 2025.

```bash
python ops_monitor.py scan --audit-db runtime.sqlite --ledger-db operator.sqlite \
  --period 3600 --baseline-end 1735725600 --end 1735732800 --labels aggregate.json
```

Omit `--labels` to read just the latency, cache and policy counters. The read-only query selects aggregate values from `ask` events. It never selects principal IDs, prompts or answer texts. The latency metric measures engine time before final audit persistence. It excludes ingress, queueing and client network time. The cache miss measure includes uncacheable operations, so a change in route mix can trigger it even if the cache is healthy.

The labels file comes from a separately controlled evaluator or measurement pipeline. The monitor accepts only aggregate counts for known component codes. For example, the following input scores a single component. Include all twelve component histograms for traffic-mix detection. Reference and serving traffic must count the same unit, such as component invocations, over comparable cohorts. Paired inputs must be identical and evaluated under the intended reference and serving configurations.

```json
{
  "window_end": 1735732800,
  "components": {
    "rag": {"labeled": 100, "correct": 89, "paired": 100, "mismatch": 2, "reference_calls": 400, "serving_calls": 380}
  }
}
```

| Indicator | Threshold |
|---|---|
| Engine latency | Fraction over 1 second exceeds 10% |
| Cache miss or input-policy block rate | Increase over fixed baseline exceeds 20 percentage points |
| Component labeled error | Error proportion exceeds 20% |
| Paired serving skew | Serving output differs from the reference on more than 10% of matched inputs |
| Component traffic mix | Absolute change in share of all component invocations exceeds 20 percentage points |

The minimum denominator for each rate is 40. The monitor emits `alert` only when the lower confidence bound exceeds the stated threshold. It uses 95% Wilson intervals for one rate and a conservative difference of two 97.5% Wilson intervals for independent samples. A window that straddles the threshold is `uncertain`. These are pointwise bounds. Correlated requests, biased labeling and repeated testing across metrics or windows limit their interpretation. Aggregation and sample floors reduce disclosure. They do not provide differential privacy.

The first alert opens an incident. Recovery requires two consecutive adjacent normal windows. Retries reuse the first recorded evidence and reject different label submissions for the same window. SQLite transactions order competing scans and triggers prevent updates and deletions through the normal ledger interface. A host administrator can replace a local ledger file. The operator reviews `open` and `transitions` in the JSON output. No paging service, outbound reporting, vendor revocation or purchased telemetry is required.

For provider retirement, run `python ops_monitor.py retirement --evidence evidence.json` against the operator evidence fields in [the experiment](../results/monitor.json). The result lists missing controls and an SHA-256 evidence digest. The example retirement rule signals readiness for owner review after at least seven days of observed zero traffic, zero active routes, a complete egress inventory, credential revocation, resolved retention obligations and a verified restore. Those are operator attestations requiring supporting system records.
