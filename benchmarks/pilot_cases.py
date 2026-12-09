"""Exercise the five-lab support workflow with repeatable, offline end-to-end cases."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from factory_pilot import DEFAULT_PROMPT, HANDBOOK, run as run_pilot


def trial(name, status, stages, cost, *, prompt=DEFAULT_PROMPT, tenant="north",
          review="approve", budget=6, line=None, text=None):
    inputs = dict(prompt=prompt, tenant=tenant, review=review, budget=budget)
    citation = None
    answer = None
    if line is not None:
        raw = HANDBOOK[tenant]
        start = sum(map(len, raw.splitlines(keepends=True)[:line-1]))
        citation = dict(source="support-handbook", revision=sha256(raw).hexdigest(), line=line,
                        start=start, end=start+len(text.encode()), text=text)
        answer = f"{text} [support-handbook, line {line}]"
    messages = ["started", "response", "complete"] if answer else ["started", "complete"]
    expected = dict(tenant=tenant, status=status, answer=answer, citation=citation, stages=stages,
                    modeled_micro_usd=cost, mobile_event_kinds=messages, delivered_answers=[answer] if answer else [])
    try:
        result = run_pilot(**inputs)
        events = result["mobile_events"]
        actual = {key: result[key] for key in ("tenant", "status", "answer", "citation", "modeled_micro_usd")}
        actual.update(stages=[item["stage"] for item in result["trace"]],
                      mobile_event_kinds=[item["kind"] for item in events],
                      delivered_answers=[item["body"] for item in events if item["kind"] == "response"])
    except Exception as exc:
        # Record the failed observation and continue executing independent cases.
        actual = {"exception": type(exc).__name__, "message": str(exc)}
    return dict(name=name, input=inputs, expected=expected, actual=actual, passed=expected == actual)


def run():
    delivered = ["retrieve", "decide", "review", "respond"]
    reviewed = delivered[:-1]
    return [
        trial("North retention, approved", "delivered", delivered, 6, line=1,
              text="Support records are kept for 30 days."),
        trial("South retention, approved", "delivered", delivered, 6, tenant="south", line=1,
              text="Support records are kept for 14 days."),
        trial("South refund citation at nonzero offset", "delivered", delivered, 6,
              prompt="What do refund requests require?", tenant="south", line=2,
              text="Refund requests require an invoice."),
        trial("Same request awaiting review", "waiting", reviewed, 3, review="pending"),
        trial("Same request rejected by reviewer", "rejected", reviewed, 3, review="reject"),
        trial("Same request below admission budget", "budget_exceeded", ["budget"], 0, budget=5),
        trial("Unknown topic without supporting evidence", "insufficient_evidence", ["retrieve"], 2,
              prompt="Unicorns?"),
        trial("Empty question stopped at input guard", "blocked", ["guard"], 0, prompt=""),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    cases = run()
    passed = sum(case["passed"] for case in cases)
    report = {"summary": {"passed": passed, "total": len(cases)}, "cases": cases}
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "pilot-cases.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{passed}/{len(cases)} integrated pilot cases passed. {path}")
    return int(passed != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
