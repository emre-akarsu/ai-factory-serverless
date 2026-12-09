"""Execute the component inventory on local, synthetic inputs without any cloud credentials."""
import argparse
import csv
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from importlib import import_module
import json
import multiprocessing
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("control", "interaction", "knowledge", "compute", "assurance")


def inventory():
    with (ROOT / "coverage.csv").open(encoding="utf-8", newline="") as stream:
        return {int(row["id"]): row for row in csv.DictReader(stream)}


def execute_suite(name):
    start = perf_counter()
    rows = import_module("benchmarks.cap_" + name).run()
    return name, rows, round((perf_counter() - start) * 1000, 3)


def assemble(suites, catalog):
    records = {}
    suite_times = {}
    for suite, rows, elapsed_ms in suites:
        suite_times[suite] = elapsed_ms
        for row in rows:
            key = row["id"]
            if key in records or key not in catalog:
                raise ValueError(f"Duplicate or unknown inventory id {key!r}")
            if not row["cases"] or not all(row.get(k) for k in ("method", "limitations", "implementation")):
                raise ValueError(f"Missing experiment evidence for {key}")
            if not any("baseline" in case for case in row["cases"]):
                raise ValueError(f"Missing paired comparison for {key}")
            for case in row["cases"]:
                if not {"name","input","expected","actual","passed"} <= case.keys() or type(case["passed"]) is not bool:
                    raise ValueError(f"Invalid case in inventory record {key}")
                if "baseline" in case:
                    baseline = case["baseline"]
                    if (not isinstance(baseline, dict) or "actual" not in baseline
                            or type(baseline.get("passed")) is not bool):
                        raise ValueError(f"Invalid comparison in inventory record {key}")
            spec = catalog[key]
            records[key] = dict(row, title=spec["capability"], group=spec["family"], suite=suite)
    if records.keys() != catalog.keys():
        raise ValueError(f"Missing inventory ids {sorted(catalog.keys() - records.keys())}")
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "suite_ms": suite_times,
            "scope": "Local pilot implementations on synthetic fixtures. No cloud resource creation.",
            "reports": [records[k] for k in sorted(records)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument("--jobs", type=int, default=len(SUITES))
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    with ProcessPoolExecutor(max_workers=min(args.jobs,len(SUITES)),
                             mp_context=multiprocessing.get_context("spawn")) as pool:
        result = assemble(pool.map(execute_suite, SUITES), inventory())
    args.output.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=args.output, delete=False, encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    Path(f.name).replace(args.output/"capabilities.json")
    cases = [c for r in result["reports"] for c in r["cases"]]
    required = [c for c in cases if c.get("gate", True)]
    observed = [c for c in cases if not c.get("gate", True)]
    required_pass = sum(c["passed"] for c in required)
    print(f"{len(result['reports'])} capabilities, {len(cases)} cases; "
          f"{required_pass}/{len(required)} required checks passed, "
          f"{sum(c['passed'] for c in observed)}/{len(observed)} observational expectations met")
    return int(required_pass != len(required))


if __name__ == "__main__":
    raise SystemExit(main())
