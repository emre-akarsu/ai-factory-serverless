# Operational monitoring experiment

Reference traffic came from 64 calls to the local assistant. The fault window ran 64 more calls and injected 64 slow observations through the same redacting Store API. Two further windows ran 64 requests each to check recovery. The published stream contains aggregate signals. Labeled quality, reference parity and component mix counts are synthetic controlled inputs.

| Strategy | True alerts | False alerts | Correct silence | Misses |
|---|---:|---:|---:|---:|
| with | 7 | 0 | 4 | 1 |
| without | 0 | 0 | 4 | 8 |
| raw_threshold | 8 | 2 | 2 | 0 |

The no-monitor baseline records no incidents. The raw-threshold comparison ignores sampling uncertainty and the sample floor. The operational detector suppressed the small memory fluctuation, missed a mild sustained skills degradation on the first window and withheld a population alert on complaint-selected graph labels. A separate window of 1,000 representative labels detected the mild skills shift. The synthetic population design is known here. The detector relies on the sampling metadata supplied by the label collector.

| Metric | Test input | Full observation | No monitor alert |
|---|---|---|---|
| latency.over_1s | 64 real engine asks plus 64 injected tail observations at 1,400 ms | alert | no |
| cache.miss_increase | Baseline repeats the same handbook query. Under fault 52 policy blocks and 64 injected misses change the eligible mix. | alert | no |
| policy.block_increase | 52 blocked requests out of 128 observed vs zero out of 64 baseline | alert | no |
| rag.error | 52/100 manually scored synthetic retrieval outcomes wrong, population fault | alert | no |
| skills.error | 23/100 wrong with a stipulated population rate of 23 percent, just above the 20 percent trigger | uncertain | no |
| graph.error | 70/100 wrong in an intentionally complaint-biased sample; underlying population stipulated healthy | insufficient | no |
| memory.error | 3/6 wrong during a normal low-volume fluctuation; underlying traffic healthy | insufficient | no |
| guardrails.error | 2/100 wrong on a healthy component | normal | no |
| decision.paired_mismatch | 45/100 identical reference/serving inputs produced different outputs | alert | no |
| mcp.mix_shift | Serving MCP volume increases from 100/1200 to 1500/2600 counted invocations | alert | no |
| vector.paired_mismatch | 0/100 paired mismatches on a healthy path | normal | no |
| skills.error | Independent follow-up window with 230 errors among 1,000 representative synthetic labels | alert | no |

The first qualifying window opens an incident. Two adjacent windows with evidence below threshold are required for recovery. A previously opened incident stays open across missing labels or ambiguous results. Provider retirement stays on hold when one route still points to it.

The [raw aggregate results](monitor.json) include all 39 indicators per window, complete label inputs and both retirement checks. Reproduce using `python -m benchmarks.monitor_cases --output results`.
