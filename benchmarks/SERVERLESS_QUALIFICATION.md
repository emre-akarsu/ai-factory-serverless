# Serverless latency and spend qualification

Run `python -m benchmarks.serverless_cases --output results` from the repository root. The JSON contains five lifecycle trials and five modeled spending scenarios. The dashboard lists the observed local timings and the inputs used for each estimate.

## Interpret a local trial

Each trial starts a new CPU child process, makes one cold request and one warm request, then submits four concurrent requests to that same single-worker cell. A virtual clock advances to 1.999 seconds and then 2 seconds since the last call. The benchmark signals reclamation, verifies the real child exited and makes a request that starts a fresh child. Local elapsed time covers the client call through its response. Each outcome checks that all three access patterns return the same generated tokens.

The 2-second deadline matches the pilot’s configured idle window. Actual provider reclaim time, network round trips, image pulls and scheduler delays require separate observations. Five local samples give a useful regression signal. Per-app mobile latency acceptance needs a response-time target and representative devices and networks.

## Model the monthly envelope

At the illustrative rate of $0.20 per allocated worker-hour, 30 isolated sessions of one active hour each use 108,090 worker-seconds with 1 second of startup and 2 seconds of idle tail per session. This gives **$6.01** for the month. Ten apps each making that demand consume **$60.05**. Under a $20 ceiling with no other costs, **99 of those 300 whole sessions** fit. A fully idle month incurs zero modeled worker-seconds. Storage, egress or API keys can still generate charges.

Use the local model with your own all-in rate, idle tail and other-cost allowance. This example models ten distinct one-hour sessions a day and reserves $5 for other monthly costs.

```python
from decimal import Decimal
from benchmarks.serverless_cases import envelope

print(envelope(
    sessions=300, active_s=3600, startup_s=1, idle_s=2,
    hourly_usd=Decimal("0.20"), other_usd=Decimal("5.00"),
))
```

Use a common pool only for apps whose identities, capacity limits and isolation requirements allow sharing. When requests overlap, estimate the union of provisioned intervals **per worker**. Sum across workers and include startup and idle tails per allocation. The fixed-session calculator assumes isolated allocations. Actual model-provider calls, storage, egress, billing increments, minimums, credits, taxes and billing delay require reconciliation. The affordability estimate operates on unrounded amounts and does not configure an account cap.

## Later provider experiment

1. Obtain approval to invoke the selected target and record the workspace, environment, endpoint version, region if known and applicable spending control. Use the existing deployment’s operational rules. Capture the account’s current rate card and credit terms.
2. Declare a device/network combination and per-app first-response, warm-response and burst objectives. Use a fixed synthetic prompt and pinned artifact. Keep session count, max replicas, instance resources and concurrency within the approved allowance.
3. Tag each request and record UTC send, first byte and completion timestamps. Correlate each request with provider worker startup, worker ID, image state and stop events where available. Distinguish fresh workers from actual image pulls. Wait for an observed stop before labeling a resume request cold.
4. Collect repeated cold, warm and four-caller burst observations across separate time windows. Report sample sizes, failures, throttling, p50 and p95. Keep unknown boot or billing classifications explicit.
5. Reconcile total allocated CPU/GPU/memory time, storage and network usage with the provider’s usage export after billing settles. Report gross cost, credits, net cost, and each variance from the local estimate. Use the provider’s supported spending control and stop conditions before raising throughput.

[Modal cold-start guidance](https://modal.com/docs/guide/cold-start) · [Modal scaling guidance](https://modal.com/docs/guide/scale) · [Modal pricing](https://modal.com/pricing)
