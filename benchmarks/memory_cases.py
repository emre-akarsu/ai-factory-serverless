"""Exercise conversation context and completed-event recall in two local SQLite studies."""
import argparse
import json
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from factory.session_memory import SessionMemory, render_context
from factory.store import Store


SCOPE = ("tenant-a", "support", "reader")
NEIGHBOR = ("tenant-b", "support", "reader")
SAMPLES = 40


def measure(call):
    """Time warm reads, including SQLite open and result materialization."""
    call()
    timings = []
    for _ in range(SAMPLES):
        start = perf_counter_ns()
        call()
        timings.append((perf_counter_ns() - start) / 1e6)
    timings.sort()
    return {f"p{p}": round(timings[ceil(SAMPLES * p / 100) - 1], 5) for p in (50, 95)}


def compare(name, prompt, settings, expected, score, baseline):
    actual, without = score(), baseline()
    return {"name": name, "input": {"prompt": prompt, **settings}, "expected": expected, "actual": actual,
            "passed": actual == expected, "baseline": {"method": "Same read in an empty scoped store with writes disabled",
                                                       "actual": without, "passed": without == expected}}


def report(rows, sample, baseline_sample, context_bytes, method, limits, findings, anti_patterns):
    metrics = [{"label": "Scenarios matched", "value": sum(r["passed"] for r in rows), "unit": "cases"},
               {"label": "Stateless baseline matched", "value": sum(r["baseline"]["passed"] for r in rows), "unit": "cases"},
               {"label": "Scenarios executed", "value": len(rows), "unit": "cases"},
               {"label": "Exact match", "value": round(100 * sum(r["passed"] for r in rows) / len(rows), 1), "unit": "%"},
               {"label": "Warm read samples per condition", "value": SAMPLES, "unit": "reads"},
               {"label": "Context returned in timed read", "value": context_bytes, "unit": "UTF-8 bytes"},
               {"label": "Model invocations", "value": 0, "unit": "calls"},
               {"label": "Model-generated tokens", "value": 0, "unit": "tokens"},
               {"label": "Provider inference charge", "value": 0, "unit": "USD"}]
    for arm, times in [("Memory", sample), ("Stateless", baseline_sample)]:
        metrics.extend({"label": f"{arm} warm read {p}", "value": value, "unit": "ms"} for p, value in times.items())
    return {"method": method + " Each condition makes one warm-up read followed by 40 local reads. "
                      "Quantiles use nearest ranks. Operators supply the recorded structured query parameters.",
            "limits": limits + " The fixed local control flow makes zero model calls and generates zero model tokens. "
                      "Context is measured as UTF-8 bytes. Provider charge covers inference only. "
                      "Host CPU, disk, backups, electricity and future model input billing are unpriced.",
            "findings": findings, "anti_patterns": anti_patterns, "metrics": metrics, "cases": rows}


def short_study(root):
    now = [100]
    path = root / "working.db"

    def open_memory(path):
        return SessionMemory(Store(path), clock=lambda: now[0], max_turns=2, ttl_seconds=10)

    mem = open_memory(path)
    baseline = open_memory(root / "working-baseline.db")
    rows = []

    def check(name, prompt, expected, conversation="alpha", scope=SCOPE, budget=4096):
        def query(service):
            return render_context(service.working_context(scope, conversation, max_bytes=budget))
        rows.append(compare(name, prompt, {"conversation": conversation, "scope": scope, "max_bytes": budget,
                                           "at": now[0]}, expected, lambda: query(mem), lambda: query(baseline)))

    check("Empty conversation", "What did I just say?", "")
    mem.append_turn(SCOPE, "alpha", "user", "Choose ferry")
    now[0] += 1
    mem.append_turn(SCOPE, "alpha", "assistant", "Booked ferry")
    check("Ordered turn replay", "What did we decide?", "user: Choose ferry\nassistant: Booked ferry")
    mem.append_turn(SCOPE, "alpha", "user", "Meet at café")
    expected = "assistant: Booked ferry\nuser: Meet at café"
    check("Window evicts oldest", "Give my last two turns.", expected)
    check("Conversation boundary", "Recall my notes from this thread.", "", conversation="beta")
    check("Tenant boundary", "Read the recent context.", "", scope=NEIGHBOR)
    last = "user: Meet at café"
    check("Unicode byte budget", "Fit the newest complete turn.", last, budget=len(last.encode("utf-8")))
    check("Oversize newest turn", "Fit a reply in two bytes.", "", budget=2)
    mem = open_memory(path)
    check("Worker restart", "Resume the same conversation.", expected)
    query = lambda service: render_context(service.working_context(SCOPE, "alpha"))
    times, control = measure(lambda: query(mem)), measure(lambda: query(baseline))
    size = len(query(mem).encode("utf-8"))
    now[0] = 111
    check("Expiry at deadline", "Recall the previous session after it expired.", "")
    mem.append_turn(SCOPE, "alpha", "user", "New visit")
    mem.store.forget(*SCOPE)
    check("Profile erasure", "What did I say before erasing my profile?", "")
    return report(rows, times, control, size,
                  "Write ordered turns into the authenticated subject and conversation. Read the newest contiguous suffix with a two-turn window, ten-second TTL and explicit byte budget.",
                  "This single-host fixture measures context assembly. The recorded prompt describes the read; an assistant does not generate an answer. Clock advances in the expiry trial are injected. Expired payloads are physically pruned on subsequent access to this conversation or on forget.",
                  ["Ordered turn replay and Worker restart return the same recent context until its deadline.",
                   "Unicode byte budget keeps a complete turn. A smaller budget returns an empty context."],
                  ["Window evicts oldest: relying on chat history for permanent decisions loses old turns.",
                   "Conversation boundary and Tenant boundary: a shared transcript key would expose a neighbor's context.",
                   "Oversize newest turn: measuring characters or dropping newer turns to fit older ones changes the context contract."])


def episodic_study(root):
    path = root / "episodes.db"
    mem = SessionMemory(Store(path), clock=lambda: 100)
    baseline = SessionMemory(Store(root / "episodic-baseline.db"), clock=lambda: 100)
    rows = []

    def query(service, scope, filters):
        return [{"id": event["id"], "outcome": event["outcome"]} for event in service.recall(scope, **filters)]

    def check(name, prompt, expected, scope=SCOPE, **filters):
        rows.append(compare(name, prompt, {"scope": scope, "filters": filters}, expected,
                            lambda: query(mem, scope, filters), lambda: query(baseline, scope, filters)))

    def try_unconsented_write(service):
        try:
            service.complete(SCOPE, "a", "travel", "arrived", 60)
        except PermissionError:
            return "consent required"
        return "accepted"

    record = compare("Default consent", "Keep a record of this trip.", {"consent": False}, "consent required",
                     lambda: try_unconsented_write(mem), lambda: try_unconsented_write(baseline))
    record["baseline"]["method"] = "Propose the same write to a second empty store with default consent"
    rows.append(record)
    mem.set_consent(SCOPE, True)
    events = [("a", "travel", "arrived", 60), ("b", "billing", "resolved", 80), ("c", "travel", "departed", 80)]
    for event in events:
        mem.complete(SCOPE, *event)
    a, b, c = [{"id": i, "outcome": o} for i, _, o, _ in events]
    check("Chronological tie ordering", "List my completed events, most recent first.", [b, c, a])
    check("Topic and time interval", "Which travel ended during the last period?", [c],
          topic="travel", since=61, until=81)
    check("Exclusive time boundary", "List completed events strictly before time 80.", [a], until=80)
    check("Neighbor profile", "Which trips were completed for this account?", [], scope=NEIGHBOR)
    check("Unknown topic", "Which garden appointments finished?", [], topic="garden")
    mem = SessionMemory(Store(path), clock=lambda: 100)
    check("Restart with limit", "Show my most recent completed case.", [b], limit=1)
    mem.correct(SCOPE, "b", "reviewed")
    amended = [{"id": "b", "outcome": "reviewed"}]
    check("Correct the outcome", "What is the corrected billing outcome?", amended, topic="billing")
    filters = {"topic": "travel", "since": 0, "until": 100}
    times = measure(lambda: query(mem, SCOPE, filters))
    control = measure(lambda: query(baseline, SCOPE, filters))
    context_bytes = len(json.dumps(query(mem, SCOPE, filters), ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8"))
    mem.delete(SCOPE, "c")
    check("Delete a completed event", "Which travel event remains after deletion?", [a], topic="travel")
    mem.set_consent(SCOPE, False)
    check("Revoke episodic consent", "Recall my completed events after opt-out.", [])
    mem.set_consent(SCOPE, True)
    check("Re-enrollment starts empty", "Does opting back in restore old events?", [])
    mem.complete(SCOPE, "z", "billing", "closed", 90)
    mem.store.forget(*SCOPE)
    check("Profile erasure", "Recall events after erasing this profile.", [])
    return report(rows, times, control, context_bytes,
                  "Store completed events after consent and recall by exact topic, half-open time range and result limit. Ties use ascending event ID. The timing trial queries two travel outcomes from three completed events.",
                  "The bounded single-host journal supports 256 events per subject. Topics are supplied by trusted callers. The returned timed context is the compact JSON list of event IDs and outcomes. Structured outcome recall cannot infer motives or reconstruct an entire conversation.",
                  ["Chronological tie ordering is deterministic across restart. Topic and time interval excludes a same-time event in another topic.",
                   "Re-enrollment starts empty after consent revocation. Correct the outcome exposes only the updated outcome."],
                  ["Correct the outcome: appending a conflicting second event leaves stale information available.",
                   "Default consent and Revoke episodic consent: collecting a permanent transcript stores more personal information than this task needs.",
                   "Exclusive time boundary: inclusive upper bounds double-count events in adjacent windows."])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    failed = False
    with TemporaryDirectory() as work:
        for filename, run in (("short-memory-cases.json", short_study), ("episodic-memory-cases.json", episodic_study)):
            result = run(Path(work))
            (args.output / filename).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            passed = sum(case["passed"] for case in result["cases"])
            print(f"{filename}: {passed}/{len(result['cases'])} passed")
            failed |= passed != len(result["cases"])
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
