"""Profile the executable capability fixtures on one host without a provider or tariff."""
import argparse
from datetime import datetime, timezone
from importlib import import_module
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
from tempfile import NamedTemporaryFile

from .capabilities import SUITES, inventory
from .profile_meter import recording


SCOPE = (
    "Elapsed time includes setup, assertions and reduced configurations executed in this component's "
    "fixture window. The first component also includes shared suite setup. Reused inputs or state from "
    "earlier components are excluded. CPU time is for the Python parent process and its threads; "
    "worker subprocess CPU, network latency and energy are unmeasured. This is fixture time per run."
)
PAIR_SCOPE = ("Paired times cover only separately timed case callbacks. Some callbacks inspect previously "
              "prepared state. Eager computations without separate timers have no per-arm latency estimate.")


def _elapsed(row):
    for field in ("duration_ms", "elapsed_ms", "latency_ms"):
        if field in row:
            return row[field]
    return None


def summarize(rows, windows, token_samples):
    first = rows[0]
    pairs = [case for case in first["cases"] if "baseline" in case]
    scores = {
        "total": len(first["cases"]), "passed": sum(c["passed"] for c in first["cases"]),
        "paired": len(pairs), "paired_enabled_passed": sum(c["passed"] for c in pairs),
        "baseline_passed": sum(c["baseline"]["passed"] for c in pairs),
    }
    signature = [(c["name"], c["passed"], c.get("baseline", {}).get("passed")) for c in first["cases"]]
    if len(signature) != len({name for name, _, _ in signature}):
        raise ValueError(f"Duplicate case label in {first['id']}")
    timings = []
    for row in rows:
        if [(c["name"], c["passed"], c.get("baseline", {}).get("passed")) for c in row["cases"]] != signature:
            raise ValueError(f"Nonrepeatable scored cases in {first['id']}")
    for i, case in enumerate(first["cases"]):
        if "baseline" not in case:
            continue
        enabled = [_elapsed(r["cases"][i]) for r in rows]
        baseline = [_elapsed(r["cases"][i]["baseline"]) for r in rows]
        if None not in enabled and None not in baseline:
            timings.append({"case": case["name"], "enabled_ms_samples": enabled, "baseline_ms_samples": baseline,
                            "enabled_ms_median": median(enabled), "baseline_ms_median": median(baseline)})
    wall = [item[0] for item in windows]
    cpu = [item[1] for item in windows]
    if any(sample != token_samples[0] for sample in token_samples):
        raise ValueError(f"Token counts changed between repetitions in {first['id']}")
    stats = [
        {"label": "Median panel wall time", "value": median(wall), "unit": "ms"},
        {"label": "Median parent-process CPU", "value": median(cpu), "unit": "ms"},
        {"label": "Enabled expectations met", "value": scores["paired_enabled_passed"], "unit": "paired cases"},
        {"label": "Baseline expectations met", "value": scores["baseline_passed"], "unit": "paired cases"},
        {"label": "Matched expectation count", "value": scores["paired"], "unit": "paired cases"},
    ]
    return {
        "id": first["id"], "cases": scores,
        "timing": {"scope": SCOPE, "wall_ms_samples": wall, "cpu_ms_samples": cpu,
                   "wall_ms_median": median(wall), "cpu_ms_median": median(cpu)},
        "paired_timings": timings, "paired_timing_scope": PAIR_SCOPE,
        "resources": {"hosted_input_tokens": 0, "hosted_output_tokens": 0, "hosted_provider_usd": 0,
                      "local_cost_usd": None, "local_model_tokens": token_samples[0],
                      "scope": "Offline execution with no provider calls. Host costs and electricity were unmetered. "
                               "Local toy model tokens cover named calls per repetition, not a commercial tokenizer."},
        "metrics": stats,
    }


def cost_scenario(profile, rate):
    """Attribute the entire component fixture window to one host at a supplied hourly rate."""
    if rate is None:
        return None
    if not math.isfinite(rate) or rate < 0:
        raise ValueError("host USD per hour must be finite and nonnegative")
    seconds = profile["timing"]["wall_ms_median"] / 1000
    return {"host_usd_per_hour": rate, "median_wall_seconds": seconds,
            "estimated_usd": seconds * rate / 3600,
            "basis": "Exclusive allocation at the supplied rate during median fixture wall time; "
                     "excludes idle capacity, storage, transfer and provider billing increments."}


def collect(repetitions=3, host_usd_per_hour=None):
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError("repetitions must be a positive integer")
    catalog = inventory()
    profiles = {}
    for suite in SUITES:
        runner = import_module("benchmarks.cap_" + suite).run
        recordings = {}
        for _ in range(repetitions):
            with recording() as meter:
                reports = runner()
            if len(reports) != len(meter.windows) or {r["id"] for r in reports} != set(meter.windows):
                raise ValueError(f"Missing or duplicate component timing in {suite}")
            for report in reports:
                identifier = report["id"]
                recordings.setdefault(identifier, []).append((report, meter.windows[identifier],
                                                               meter.tokens.get(identifier, [])))
        for identifier, repeats in recordings.items():
            if identifier in profiles or identifier not in catalog or len(repeats) != repetitions:
                raise ValueError(f"Invalid profile repetition for {identifier}")
            profile = summarize(*zip(*repeats))
            profile["resources"]["local_cost_scenario"] = cost_scenario(profile, host_usd_per_hour)
            profiles[identifier] = profile
    if set(profiles) != set(catalog):
        raise ValueError("Incomplete capability profile")
    return {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
            "repetitions": repetitions, "timing_method": SCOPE, "paired_timing_method": PAIR_SCOPE,
            "denominators": "Unique labeled case counts per repetition. Overlapping fixtures, paired subsets "
                            "and repeated timings do not create independent quality examples.",
            "environment": {"python": platform.python_version(), "architecture": platform.machine(),
                            "os": platform.system()}, "profiles": {str(k): profiles[k] for k in sorted(profiles)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results/component-profiles.json"),
                        help="JSON path or existing result directory")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--host-usd-per-hour", type=float,
                        help="Optional exclusive-host hourly rate for a local cost scenario")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be a positive integer")
    if args.host_usd_per_hour is not None and (not math.isfinite(args.host_usd_per_hour) or args.host_usd_per_hour < 0):
        parser.error("--host-usd-per-hour must be finite and nonnegative")
    result = collect(args.repetitions, args.host_usd_per_hour)
    dest = args.output if args.output.suffix == ".json" else args.output / "component-profiles.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=dest.parent, delete=False, encoding="utf-8") as stream:
        temp = stream.name
        try:
            json.dump(result, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        except Exception:
            Path(temp).unlink(missing_ok=True)
            raise
    os.replace(temp, dest)
    print(f"Profiled {len(result['profiles'])} capabilities, {args.repetitions} repetitions. {dest}")


if __name__ == "__main__":
    main()
