"""Measure local scale-to-zero and calculate a scenario-only monthly spend envelope."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_HALF_UP
import json
from math import ceil
from pathlib import Path
import platform
from statistics import median
from threading import Barrier
from time import perf_counter

from lab_compute import Cell, generate


FIXTURE = {"op": "generate", "prompt": ["query", "evidence"], "count": 4}
DAYS = 30
BUDGET = Decimal("20")
RATE = Decimal("0.20")
TO_CENTS = Decimal("0.01")
SCENARIO = (
    "Thirty days. Each isolated session starts a fresh CPU worker. The model charges one "
    "chosen all-in worker-hour rate for startup, active work and the entire idle tail. "
    "Separate sessions do not overlap on a worker. Storage, model APIs, traffic and taxes "
    "must be entered through the other-cost allowance. Credits are excluded."
)


def dollars(value):
    return str(value.quantize(TO_CENTS, rounding=ROUND_HALF_UP))


def envelope(*, sessions, active_s, startup_s, idle_s, hourly_usd=RATE, other_usd=Decimal(0)):
    """Bound whole sessions using unrounded costs; input dollars are Decimal values."""
    for value in (sessions, active_s, startup_s, idle_s):
        if type(value) is not int or value < 0:
            raise ValueError("Session counts and durations must be nonnegative whole numbers")
    if not hourly_usd.is_finite() or not other_usd.is_finite() or min(hourly_usd, other_usd) < 0:
        raise ValueError("Monthly allowance and hourly rate must be finite and nonnegative")
    seconds = active_s + startup_s + idle_s
    # Work in dollar-seconds so one-third cent/hour costs never round before admission.
    session_units = hourly_usd * seconds
    budget_units = (BUDGET - other_usd) * 3600
    estimated_units = session_units * sessions + other_usd * 3600
    affordable = sessions if session_units == 0 else int(max(0, budget_units) // session_units)
    admitted = min(sessions, affordable) if budget_units >= 0 else 0
    return {
        "worker_seconds": seconds * sessions,
        "monthly_compute_usd": dollars(session_units * sessions / 3600),
        "monthly_total_usd": dollars(estimated_units / 3600),
        "within_budget": estimated_units <= BUDGET * 3600,
        "affordable_planned_sessions": admitted,
        "unfunded_sessions": sessions - admitted,
        "other_costs_alone_exceed_budget": other_usd > BUDGET,
    }


def distribution(values):
    return {"n": len(values), "median": round(median(values), 3),
            "p95_nearest_rank": round(sorted(values)[ceil(.95 * len(values)) - 1], 3)}


def time_request(cell):
    start = perf_counter()
    answer = cell.call("demo", FIXTURE)
    return answer, (perf_counter() - start) * 1000


def cycle():
    # Only eligibility time is virtual. Cell.call, child exit and all durations use real processes.
    now = [0.0]
    cell = Cell("local", {"demo"}, clock=lambda: now[0])
    expected = generate(FIXTURE["prompt"], FIXTURE["count"])[0]
    try:
        first, cold_ms = time_request(cell)
        warm, warm_ms = time_request(cell)
        barrier = Barrier(4, timeout=10)

        def concurrent_call(_):
            barrier.wait()
            return time_request(cell)

        with ThreadPoolExecutor(max_workers=4) as pool:
            start = perf_counter()
            burst = list(pool.map(concurrent_call, range(4)))
            burst_ms = (perf_counter() - start) * 1000
        first_worker_starts = cell.starts
        now[0] = 1.999
        held = not cell.reclaim(idle_seconds=2)
        worker = cell.process
        now[0] = 2
        start = perf_counter()
        reclaimed = cell.reclaim(idle_seconds=2)
        shutdown_ms = (perf_counter() - start) * 1000
        exited = worker is not None and worker.poll() is not None and cell.process is None
        restarted, restart_ms = time_request(cell)
        return {
            "outcomes": {"answers_match": all(answer == expected for answer in
                        [first, warm, restarted, *(answer for answer, _ in burst)]),
                        "starts_at_burst_end": first_worker_starts,
                        "retained_before_deadline": held, "reclaimed_at_deadline": reclaimed,
                        "worker_exited": exited, "starts_after_resume": cell.starts},
            "timings_ms": {"initial_cold": cold_ms, "warm": warm_ms, "burst_wall": burst_ms,
                           "burst_requests": [ms for _, ms in burst], "shutdown": shutdown_ms,
                           "cold_after_idle": restart_ms},
        }
    finally:
        cell.stop()


def run():
    trials = [cycle() for _ in range(5)]
    target = {"answers_match": True, "starts_at_burst_end": 1, "retained_before_deadline": True,
              "reclaimed_at_deadline": True, "worker_exited": True, "starts_after_resume": 2}
    timings = {}
    for label in trials[0]["timings_ms"]:
        values = [t["timings_ms"][label] for t in trials]
        timings[label] = distribution([x for run in values for x in run] if label == "burst_requests" else values)
    cases = [{
        "name": "Cold start, warm reuse, four concurrent callers, idle shutdown and restart",
        "input": {"request": FIXTURE, "cycles": 5, "concurrent_callers": 4, "max_workers": 1,
                  "idle_threshold_s": 2, "virtual_eligibility_checks_s": [1.999, 2]},
        "expected": target, "actual": [t["outcomes"] for t in trials],
        "passed": all(t["outcomes"] == target for t in trials),
        "detail": {"local_elapsed_ms": timings,
                   "timing_scope": "Full call at the local client; four callers serialize on one CPU cell. "
                                   "Shutdown time measures real child exit after a virtual idle deadline."},
    }]
    for name, count, seconds, startup, idle, other, expected in [
        ("Idle month, scale to zero", 0, 0, 1, 2, "0", ("0.00", True, 0)),
        ("One active hour each day", DAYS, 3600, 1, 2, "0", ("6.01", True, 30)),
        ("Ten apps, one isolated active hour each day", 10 * DAYS, 3600, 1, 2, "0", ("60.05", False, 99)),
        ("One worker kept warm for the month", 1, 24 * DAYS * 3600, 0, 0, "0", ("144.00", False, 0)),
        ("Daily hour with fifteen dollars reserved for other costs", DAYS, 3600, 1, 2, "15", ("21.01", False, 24)),
    ]:
        result = envelope(sessions=count, active_s=seconds, startup_s=startup, idle_s=idle,
                          other_usd=Decimal(other))
        answer = {k: result[k] for k in ("monthly_total_usd", "within_budget", "affordable_planned_sessions")}
        expected_result = dict(zip(answer, expected, strict=True))
        cases.append({"name": name, "input": {"days": DAYS, "sessions": count,
                      "active_seconds_each": seconds, "startup_seconds_each": startup,
                      "idle_tail_seconds_each": idle, "assumed_worker_hour_usd": str(RATE),
                      "other_monthly_usd": other, "monthly_budget_usd": str(BUDGET)},
                      "expected": expected_result, "actual": answer, "passed": answer == expected_result,
                      "detail": result})
    return {"method": SCENARIO, "cases": cases, "local_timings_ms": timings,
            "runtime": {"python": platform.python_version(), "system": platform.system(), "arch": platform.machine()},
            "trials": trials, "provider_measurements": None,
            "limits": "Local CPU process starts exclude network, image pulls and cloud scheduling. "
                      "A two-second virtual idle threshold models the policy; it does not measure a provider's reclaim time. "
                      "All price coefficients are illustrative. There is no provider charge observation or account spending control."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    data = run()
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "serverless-cases.json"
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    passed = sum(c["passed"] for c in data["cases"])
    print(f"{passed}/{len(data['cases'])} local serverless lifecycle and budget cases passed. {path}")
    return int(passed != len(data["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
