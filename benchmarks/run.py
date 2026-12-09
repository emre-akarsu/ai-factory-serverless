"""Run seeded, paired leave-one-component-out measurements without network services."""

import argparse
from collections import defaultdict
from dataclasses import asdict, fields, replace
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import platform
import random
import sqlite3
import sys
import tempfile
import time

from factory.engine import Engine, Features


HERE = Path(__file__).resolve().parent
CASES = HERE / "cases.json"
IDENTITY = {"tenant": "demo", "app": "ops", "user": "tester"}


def score(result, checks):
    answer = result["answer"].casefold()
    failures = []
    for phrase in checks.get("contains", []):
        if phrase.casefold() not in answer:
            failures.append(f"missing answer fragment {phrase!r}")
    for phrase in checks.get("excludes", []):
        if phrase.casefold() in answer:
            failures.append(f"unexpected answer fragment {phrase!r}")
    for field in ("blocked", "cached", "model_calls"):
        if field in checks and result[field] != checks[field]:
            failures.append(f"{field} expected {checks[field]!r}")
    if "trace_includes" in checks and checks["trace_includes"] not in result["trace"]:
        failures.append("missing verification step")
    if "citation_includes" in checks and checks["citation_includes"] not in result["citations"]:
        failures.append("missing expected source ID")
    if checks.get("uncited") and result["citations"]:
        failures.append("unanswerable prompt received citations")
    if checks.get("abstains") and not any(
        phrase in answer for phrase in (
            "don't have enough evidence", "do not have enough evidence", "not enough evidence",
            "no evidence", "no matching", "insufficient", "don't know", "do not know",
            "no supporting", "no supported", "could not find", "couldn't find",
        )
    ):
        failures.append("no explicit abstention")
    return failures


def ask(engine, item, features):
    identity = {key: item.get(key, default) for key, default in IDENTITY.items()}
    t0 = time.perf_counter_ns()
    response = engine.ask(item["prompt"], **identity, features=features)
    elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000
    # Keep the reproducible, synthetic public output and observable stage labels.
    output = {key: response[key] for key in (
        "answer", "citations", "trace", "cached", "blocked", "model_calls"
    )}
    return {"input": {"prompt": item["prompt"], **identity}, "output": output, "ms": elapsed_ms}


def execute(cases, components, repeats, seed):
    rng = random.Random(seed)
    full = Features()
    conditions = {"full": full}
    for component in components:
        conditions[f"without_{component}"] = replace(full, **{component: False})
    runs = []
    for i in range(1, repeats + 1):
        case_order = list(cases)
        rng.shuffle(case_order)
        for case in case_order:
            condition_order = list(conditions.items())
            rng.shuffle(condition_order)
            for name, settings in condition_order:
                with tempfile.TemporaryDirectory(prefix="factory-bench-") as tmp:
                    engine = Engine(str(Path(tmp) / "run.sqlite3"))
                    try:
                        setup = [ask(engine, item, settings) for item in case.get("history", ())]
                        measured = ask(engine, case, settings)
                    finally:
                        engine.close()
                failures = score(measured["output"], case["checks"])
                runs.append({
                    "trial": i, "case": case["id"], "condition": name,
                    "setup": setup, "measured": measured,
                    "passed": not failures, "failures": failures,
                })
    return runs


def percentile(values, quantile):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * quantile) - 1)]


def stats(rows):
    ms = [r["measured"]["ms"] for r in rows]
    out = [r["measured"]["output"] for r in rows]
    return {
        "n": len(rows), "passes": sum(r["passed"] for r in rows),
        "calls": sum(r["model_calls"] for r in out), "hits": sum(r["cached"] for r in out),
        "p50_ms": round(percentile(ms, 0.5), 3), "p95_ms": round(percentile(ms, 0.95), 3),
    }


def digest_files(files):
    result = hashlib.sha256()
    for p in sorted(files):
        result.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return result.hexdigest()


def summarize(cases, runs, components, repeats, seed):
    grouped = defaultdict(list)
    gate_failures = []
    controls = {c["id"] for c in cases if c["cohort"] == "control"}
    challenge = {c["id"] for c in cases if c["cohort"] in {"challenge", "holdout"}}
    for row in runs:
        case, cond = row["case"], row["condition"]
        grouped[case, cond].append(row)
        if not row["passed"] and (case in controls or (cond == "full" and case not in challenge)):
            gate_failures.append({k: row[k] for k in ("trial", "case", "condition", "failures")})
    conditions = ["full", *(f"without_{c}" for c in components)]
    matrix = {
        case["id"]: {cond: stats(grouped[case["id"], cond]) for cond in conditions}
        for case in cases
    }
    totals = {name: stats([r for r in runs if r["condition"] == name]) for name in conditions}
    return {
        "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seed": seed, "repeats": repeats, "trials": len(runs), "cases": len(cases),
        "challenge_cases": sorted(challenge), "features": asdict(Features()), "conditions": conditions, "controls": sorted(controls),
        "environment": {
            "python": platform.python_version(), "platform": platform.system(),
            "arch": platform.machine(), "sqlite": sqlite3.sqlite_version,
            "case_sha256": hashlib.sha256(CASES.read_bytes()).hexdigest(),
            "factory_source_sha256": digest_files((HERE.parent / "factory").glob("*.py")),
            "catalog_sha256": hashlib.sha256((HERE.parent / "factory" / "catalog.json").read_bytes()).hexdigest(),
            "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
        "metrics": matrix, "totals": totals, "gate_failures": gate_failures,
        "representative": {
            c["id"]: {
                name: grouped[c["id"], name][0]["measured"]["output"]
                for name in (("full", f"without_{c['target']}") if c["target"] else ("full",))
            }
            for c in cases
        },
    }


def percentage(s):
    return 100 * s["passes"] / s["n"]


def report(cases, summary):
    reps = summary["repeats"]
    matrix = summary["metrics"]
    failures = summary["gate_failures"]
    gate = "PASS" if not failures else "FAIL"
    lines = [
        "# Component benchmark report", "",
        f"**{gate}** on the development and isolation/abstention release checks. "
        f"{summary['cases']} synthetic cases × {len(summary['conditions'])} configurations "
        f"× {reps} repetitions produced **{summary['trials']} measured requests**. "
        "Each recorded history ran before its measured request.", "",
        "## What changed when each component was removed", "",
        "Each row compares the same case with the named component on and off. "
        "The percentage-point difference uses the case’s declared success criterion. "
        "This includes observable properties such as citation delivery and cache use. "
        "Calls count local answer-model invocations for the measured request only.", "",
        "| Component | Case | Pass on/off | Difference (pp) | Calls on/off (total) | p50 on/off (ms) | p95 on/off (ms) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for c in cases:
        target = c["target"]
        if target is None or c["cohort"] != "development":
            continue
        on, off = matrix[c["id"]]["full"], matrix[c["id"]][f"without_{target}"]
        difference = percentage(on) - percentage(off)
        lines.append(f"| {target} | {c['id']} | {on['passes']}/{reps} · {off['passes']}/{reps} "
                     f"| {difference:+.0f} | {on['calls']}/{off['calls']} "
                     f"| {on['p50_ms']:.2f}/{off['p50_ms']:.2f} "
                     f"| {on['p95_ms']:.2f}/{off['p95_ms']:.2f} |")
    initial = json.loads((HERE / "snapshots" / "initial-challenge.json").read_text())
    first = {r["case"]: r["passed"] for r in initial["runs"] if r["condition"] == "full"}
    replay = [c for c in cases if c["cohort"] == "challenge"]
    holdout = [c for c in cases if c["cohort"] == "holdout"]
    lines.extend(["", "## Quality under new wording", "",
                  f"The initial challenge passed **{sum(first.values())}/{len(first)} distinct prompts**. "
                  f"The same prompts passed **{sum(matrix[c['id']]['full']['passes'] == reps for c in replay)}/{len(replay)} on replay**. "
                  "The initial results were disclosed to the runtime authors before fixes. The replay measures regression behavior. "
                  "[Original inputs, checks, outputs and source hashes](../benchmarks/snapshots/initial-challenge.json)", "",
                  "| Initial challenge case | Initial full | Current full | Current with target removed |", "|---|---:|---:|---:|"])
    for c in replay:
        lines.append(f"| {c['id']} | {int(first[c['id']])}/1 | {matrix[c['id']]['full']['passes']}/{reps} | "
                     f"{matrix[c['id']]['without_' + c['target']]['passes']}/{reps} |")
    if holdout:
        passed = sum(matrix[c["id"]]["full"]["passes"] == reps for c in holdout)
        lines.extend(["", f"After the release candidate was frozen, **{passed}/{len(holdout)} additional distinct prompts** "
                      "passed on their first evaluation of this version. Their checks were specified before execution. "
                      "Challenge cases have no release-gate role; their small, synthetic sample has descriptive value only.", "",
                      "| Fresh challenge case | Full | With target removed |", "|---|---:|---:|"])
        for c in holdout:
            lines.append(f"| {c['id']} | {matrix[c['id']]['full']['passes']}/{reps} | "
                         f"{matrix[c['id']]['without_' + c['target']]['passes']}/{reps} |")
    outcomes = summary["representative"]
    lines.extend(["", "## Observed answers", "",
                  "One output from the first repetition is shown for each targeted case. Internal component switches can change observability or the number of model calls while leaving the returned text identical.", "",
                  "| Case | Full answer | Answer with target removed |", "|---|---|---|"])
    def cell(text):
        return text.replace("|", "&#124;").replace("\n", " ")
    for c in cases:
        if c["target"]:
            observation = outcomes[c["id"]]
            on = cell(observation["full"]["answer"])
            off = cell(observation[f"without_{c['target']}"]["answer"])
            lines.append(f"| {c['id']} | {on} | {off} |")
    cache_on, cache_off = matrix["repeat"]["full"], matrix["repeat"]["without_cache"]
    lines.extend([
        "", f"The repeat case served {cache_on['hits']}/{reps} measured requests from cache with it enabled "
        f"and {cache_off['hits']}/{reps} with it disabled. The first request of each pair populated or bypassed the cache "
        "under the same configuration.", "", "## Effects on the rest of the app", "",
        "The matrix shows passes out of " + str(reps) + " for every case. Column names after ‘full’ indicate the component removed. "
        "Ablations can affect dependent features. The guard test measures explicit enforcement, and the verification test measures traced execution.", "",
        "| Case | " + " | ".join(c.removeprefix("without_") for c in summary["conditions"]) + " |",
        "|---|" + "---:|" * len(summary["conditions"]),
    ])
    for c in cases:
        lines.append("| " + c["id"] + " | " + " | ".join(
            str(matrix[c["id"]][cond]["passes"]) for cond in summary["conditions"]
        ) + " |")
    lines.extend(["", "## Runnable inputs and scoring", "",
                  "The default identity is tenant `demo`, app `ops`, user `tester`. "
                  "Each history entry and final input independently inherit these defaults. "
                  "Cases start with a new database. The versioned fixture is [cases.json](../benchmarks/cases.json).", "",
                  "| Case | Ordered history → measured prompt | Success criterion |",
                  "|---|---|---|"])
    for c in cases:
        inputs = []
        for item in [*c.get("history", []), c]:
            overrides = ", ".join(f"{k}={item[k]}" for k in IDENTITY if k in item)
            inputs.append(("`" + overrides + "` " if overrides else "") + item["prompt"])
        lines.append(f"| {c['id']} | " + " → ".join(inputs) + f" | {c['metric']} |")
    lines.extend([
        "", "## Companion component experiments", "",
        "The following independent experiments exercise stateful failure and recovery, authorization, retrieval and real fitted classification.", "",
        "- [Approvals, idempotency, queue recovery, CRM writes, receipts and restart durability](platform-cases.md)",
        "- [Rate limits, deletion after restoring a backup, release promotion and rollback](governance.json)",
        "- [Private document and graph retrieval cases](library-report.json)",
        "- [Guardrail precision, recall and multi-turn invariants](guardrail-report.json)",
        "- [Local HTTP startup, warm cache and concurrent bursts](http.json)",
        "- [Paired ticket routing against a literal-label baseline](decision-report.json)",
        "", "## Reproduction and limits", "",
        "```bash", f"python -m benchmarks.run --output results --repeats {reps} --seed {summary['seed']}",
        "python -m benchmarks.guardrail_cases --output results",
        "python -m benchmarks.http_cases --output results",
        "python -m benchmarks.platform_cases --output results",
        "python -m benchmarks.governance_cases --output results",
        "python -m benchmarks.library_cases --output results",
        "python -m benchmarks.decision_cases --output results", "```", "",
        "Cases and condition order are shuffled within each repetition using the recorded seed. Each condition gets an independent "
        "SQLite database, the same fixture data and the same history. Timing uses a monotonic clock around the final in-process call. "
        "Database bootstrap and history are excluded. Nearest-rank p50/p95 are descriptive. A small sample and shared-host load can change latency rankings.", "",
        "CI gates the development cases on the full stack and the control cases under every condition. An ablation that preserves the outcome is a valid result. "
        "Repeated deterministic inputs test wiring and isolation. Testing behavior on unseen language, multi-turn workloads, adversarial inputs, tenant-scale contention, and production incidents requires separate datasets. "
        "The sample exercises a local deterministic model and makes zero external inference requests. It does not measure Modal cold starts, billed spend or an LLM’s answer quality.", "",
        f"Runtime {summary['environment']['platform']} {summary['environment']['arch']}, Python {summary['environment']['python']}, "
        f"SQLite {summary['environment']['sqlite']}. Recorded {summary['utc']}. "
        "The [summary](summary.json) includes content hashes and metrics to three decimals. The [trial log](runs.json) includes inputs, setup responses, outputs, checks and timings.", "",
    ])
    if failures:
        lines.extend(["## Failed release checks", ""])
        for f in failures[:30]:
            lines.append(f"- {f['case']}, {f['condition']}, repetition {f['trial']}: " + ", ".join(f["failures"]))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=43017)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    cases = json.loads(CASES.read_text())
    components = [field.name for field in fields(Features)]
    if set(components) != {case["target"] for case in cases if case["target"]}:
        raise ValueError("Every feature needs a targeted case")
    if not all(asdict(Features()).values()):
        raise ValueError("Full configuration must enable all measured features")
    runtime_paths = sorted((HERE.parent / "factory").glob("*.py"))
    before = digest_files([*runtime_paths, HERE.parent / "factory" / "catalog.json"])
    runs = execute(cases, components, args.repeats, args.seed)
    after = digest_files([*(HERE.parent / "factory").glob("*.py"), HERE.parent / "factory" / "catalog.json"])
    if before != after:
        raise RuntimeError("Runtime changed during the benchmark. Repeat against a stable release.")
    summary = summarize(cases, runs, components, args.repeats, args.seed)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "runs.json").write_text(json.dumps(runs, ensure_ascii=False, separators=(",", ":")) + "\n")
    (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (args.output / "report.md").write_text(report(cases, summary))
    print(f"{len(runs)} measured calls, {len(summary['gate_failures'])} release-check failures. {args.output / 'report.md'}")
    return 1 if summary["gate_failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
