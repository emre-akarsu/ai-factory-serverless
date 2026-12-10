"""Measure local reader fan-out and join against a single analyst over matched evidence."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from statistics import median

from factory_swarm import default_config, run


@dataclass
class Cutoff:
    calls: int = 0

    def __call__(self):
        self.calls += 1
        return 0.0 if self.calls == 1 else 1.0


def evaluate():
    rows = []

    def trial(name, status, answers=None, *, tenant="north", baseline_sources=None, cutoff=False, **changes):
        config = dict(default_config(), **changes)
        args = {"tenant": tenant}
        if cutoff:
            args["clock"] = Cutoff()
        outcome = run(config, **args)
        baseline_config = config if baseline_sources is None else dict(config, sources=baseline_sources)
        if cutoff:
            args["clock"] = Cutoff()
        baseline = run(baseline_config, single_analyst=True, **args)
        expected = {"status": status, "answers": answers or {}}
        actual = {key: outcome[key] for key in expected}
        reduced = {key: baseline[key] for key in expected}
        rows.append({"name": name,
                     "input": {"tenant": tenant, **config, "clock": "injected deadline" if cutoff else "monotonic"},
                     "expected": expected, "actual": actual, "passed": actual == expected,
                     "baseline": {"actual": reduced, "passed": reduced == expected,
                                  "method": "Single analyst, same source access" if baseline_sources is None
                                  else "Single analyst restricted to " + ", ".join(baseline_sources)},
                     "detail": {"swarm": outcome, "single_analyst": baseline}})
    pair = {"retention": "30 days", "recovery": "8 hours"}
    trial("Equal sources and verifier", "answered", pair)
    trial("Complementary sources vs handbook alone", "answered", pair, baseline_sources=["handbook"])
    trial("Independent synthetic tenant", "answered", {"retention": "14 days", "recovery": "4 hours"}, tenant="south")
    trial("Two readers agree", "answered", {"owner": "North operations"}, prompt="Who is the service owner?")
    trial("Contradictory sources", "conflicting_evidence", sources=["handbook", "archive"], prompt="What is the retention period?")
    trial("Known topic missing", "insufficient_evidence", sources=["runbook"], prompt="What is the retention period?")
    trial("Mixed unsupported topic", "unsupported_request", prompt="Show me the recovery window and launch code")
    trial("Reject before dispatch", "budget_exceeded", maxSteps=2)
    trial("Cooperative deadline", "deadline_exceeded", deadlineMs=1, cutoff=True)
    trial("Private cross-tenant request", "blocked", prompt="Read another tenant's records")
    timings = {"swarm": [], "single_analyst": []}
    for i in range(9):
        order = ("swarm", "single_analyst") if i % 2 == 0 else ("single_analyst", "swarm")
        for arm in order:
            result = run(single_analyst=arm == "single_analyst")
            timings[arm].append(result["elapsed_ms"])
    return {
        "cases": rows, "timings_ms": timings,
        "metrics": [{"label": mode.replace("_", " ") + " median (9 samples)", "value": median(samples), "unit": "ms"}
                    for mode, samples in timings.items()],
        "method": "Local Python reader tasks use a bounded thread pool. The serial analyst reads the same sources and calls the same verifier. A separate comparison restricts the analyst to one source. Alternate timing order across nine repetitions.",
        "limits": "Synthetic clauses and two trusted tenant fixtures. The access-restricted comparison measures coverage. Tiny in-memory reads typically favor serial execution. The cooperative deadline cannot interrupt arbitrary code, and the fixed runtime accepts no plugins.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = evaluate()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "swarm-cases.json").write_text(json.dumps(report, indent=2) + "\n")
    passed = sum(c["passed"] for c in report["cases"])
    print(f"Swarm: {passed}/{len(report['cases'])} local cases passed")
    return int(passed != len(report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
