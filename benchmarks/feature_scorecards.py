"""Describe paired leave-one-feature-out results using only the recorded local calls."""
from collections import Counter
import math

from benchmarks.run import percentile


# Each signal is observable in the response contract. Some correctly abstaining
# responses pass without emitting it, so we report signal frequency separately.
FEATURES = {
    "rag": ("responses citing evidence", "citations", (),
            "An unsupported date can require abstention even when a related passage matches. Score the answer and source together."),
    "graph": ("responses traversing a graph edge", "trace", ("graph",),
              "Treating any related contact as the requested owner or deputy can turn a connected record into an unsupported assertion."),
    "memory": ("responses using scoped memory", "trace", ("memory",),
               "Recall must follow the latest authorized update. Measuring one successful read misses stale values and cross-scope reuse."),
    "cache": ("response-cache hits", "cached", (),
              "A repeated prompt measures a hit after priming. Applying its latency to first requests or a different tenant overstates savings."),
    "guardrails": ("policy blocks", "blocked", (),
                   "Block frequency alone rewards overblocking. Inspect permitted prompts and restricted requests in the separate guardrail evaluation."),
    "skills": ("registered skill invocations", "trace", ("skills",),
               "Returning the first rollback step exercises one skill contract. A production change also needs authority, execution and recovery checks."),
    "mcp": ("responses using the local MCP tool", "trace", ("mcp",),
            "The currency amount returned by the calculator is its answer. Using it as the cost of invoking MCP misprices the transport."),
    "a2a": ("responses delegated to the triage agent", "trace", ("a2a",),
            "A correct triage answer alone cannot show which agent handled it. Inspect the delegation trace and evaluate remote failures separately."),
    "loop": ("responses recording verification or review", "trace", ("verified", "needs-review"),
             "A verification label can coexist with a wrong answer. Disputed evidence should lead to review and ordinary factual answers still need source checks."),
    "explain": ("responses displaying citations", "citations", (),
                "Counting source IDs alone can reward irrelevant citations. Verify each cited passage supports the requested fact."),
    "decision": ("responses using the local ticket classifier", "trace", ("decision",),
                 "A familiar ticket phrase can mask errors on ambiguous requests. Retain abstentions and inspect class-specific misses."),
    "vector": ("responses using hybrid retrieval", "trace", ("hybrid",),
               "A synonym match can increase recall while admitting an irrelevant document. Include unknown terms and score correct abstentions."),
}


def _signal(output, field, labels):
    value = output.get(field)
    if value is None:
        return None
    if field == "trace":
        return any(label in value for label in labels)
    return bool(value)


def feature_scorecard(feature, fixtures, events):
    """Compare identical target scenarios and repetitions in full and component-off arms."""
    signal, field, labels, warning = FEATURES[feature]
    targets = {f["id"]: f for f in fixtures if f["target"] == feature}
    conditions = ("full", "without_" + feature)
    arms = {arm: {} for arm in conditions}
    for event in events:
        arm = event["condition"]
        if arm in arms and event["case"] in targets:
            key = (event["case"], event["trial"])
            if key in arms[arm]:
                raise ValueError(f"Duplicate {arm} repetition for {key}")
            arms[arm][key] = event
    full, off = (arms[arm] for arm in conditions)
    if not full or set(full) != set(off) or {case for case, _ in full} != set(targets):
        raise ValueError(f"Incomplete paired evidence for {feature}")
    keys = sorted(full)
    for key in keys:
        a, b = full[key], off[key]
        if (a["measured"].get("input") != b["measured"].get("input")
                or [s.get("input") for s in a["setup"]] != [s.get("input") for s in b["setup"]]):
            raise ValueError(f"Mismatched inputs or setup history for {key}")

    metrics = []
    findings = []
    notes = []
    pairs = len(keys)
    prompts = len({f["prompt"] for f in targets.values()})
    cohorts = Counter(f["cohort"] for f in targets.values())
    metrics.append({"label": "Paired final requests", "value": pairs, "unit": "pairs"})
    notes.append(f"{len(targets)} of {len(fixtures)} fixture scenarios target this switch, with "
                 f"{prompts} distinct final prompt texts across "
                 + ", ".join(f"{n} {name}" for name, n in sorted(cohorts.items())) + ". "
                 "Timing pools their final requests at their observed frequencies. Setup calls and engine startup are excluded.")
    # Keep the two arms comparable if a historic producer omitted a measurement.
    complete_times = all(isinstance(r["measured"].get("ms"), (int, float))
                         and math.isfinite(r["measured"]["ms"]) and r["measured"]["ms"] >= 0
                         for arm in arms.values() for r in arm.values())
    complete_calls = all(type(r["measured"]["output"].get("model_calls")) is int
                         and r["measured"]["output"]["model_calls"] >= 0
                         for arm in arms.values() for r in arm.values())
    for name, arm in (("Enabled", full), ("Feature off", off)):
        if complete_times:
            times = [arm[k]["measured"]["ms"] for k in keys]
            for quantile in (.50, .95):
                metrics.append({"label": f"{name} p{int(100 * quantile)} latency",
                                "value": round(percentile(times, quantile), 3), "unit": "ms"})
        if complete_calls:
            local_calls = sum(arm[k]["measured"]["output"]["model_calls"] for k in keys)
            metrics.append({"label": f"{name} local model calls", "value": local_calls, "unit": "calls"})
        observed = [_signal(arm[k]["measured"]["output"], field, labels) for k in keys]
        if all(x is not None for x in observed):
            metrics.append({"label": f"{name} {signal}", "value": sum(observed), "unit": "requests"})

    if complete_times:
        notes.append(f"Nearest-rank p50 and p95 each use {pairs} observations per arm. "
                     "Timings cover local Engine.ask on synthetic inputs. Repetitions share fixtures.")
    else:
        notes.append("The trial record omits a usable latency in at least one arm; paired latency is unavailable.")
    if not complete_calls:
        notes.append("Local model-call counters are incomplete in the measured responses.")
    notes.append("The benchmark runs offline. The model-call counter measures local engine work. "
                 "The runner records no tokenizer, hosted requests, provider billing or machine-energy telemetry. "
                 "Per-cohort token usage and infrastructure dollar costs are unmeasured.")

    outcomes = Counter((bool(full[k]["passed"]), bool(off[k]["passed"])) for k in keys)
    findings.append(f"Of {pairs} paired requests, {outcomes[True, False]} passed only with the feature enabled "
                    f"and {outcomes[False, True]} passed only with it disabled. Both configurations passed "
                    f"{outcomes[True, True]} and both missed {outcomes[False, False]}.")
    outputs = [(full[k]["measured"]["output"], off[k]["measured"]["output"]) for k in keys]
    if all("answer" in a and "answer" in b for a, b in outputs):
        same_answer = sum(a["answer"] == b["answer"] for a, b in outputs)
        findings.append(f"The returned answer text was identical in {same_answer}/{pairs} pairs. "
                        "The case checks can also depend on explicit abstention, caching, policy decisions or source evidence.")
    if all(_signal(out, field, labels) is not None for pair in outputs for out in pair):
        on_signal = sum(_signal(a, field, labels) for a, _ in outputs)
        off_signal = sum(_signal(b, field, labels) for _, b in outputs)
        findings.append(f"The enabled arm recorded {on_signal}/{pairs} {signal}. "
                        f"The feature-off arm recorded {off_signal}/{pairs}.")
    for case_id, fixture in targets.items():
        selected = [k for k in keys if k[0] == case_id]
        correct = [sum(arm[k]["passed"] for k in selected) for arm in (full, off)]
        findings.append(f"“{fixture['prompt']}” ({fixture['cohort']}) met its checks "
                        f"{correct[0]}/{len(selected)} times enabled and {correct[1]}/{len(selected)} times with the feature off.")
    return {"metrics": metrics, "findings": findings, "anti_patterns": [warning], "measurement_notes": notes}
