"""Run a synthetic, offline end-to-end feedback training and rollback experiment."""
import argparse
import json
from pathlib import Path
import tempfile

from factory.engine import Engine
from factory.learning import BASE, SOURCE, evaluate_candidate, promote_candidate, rollback_candidate


def _pack(pairs):
    return {"source": SOURCE, "examples": [{"route": route, "text": text} for route, text in pairs]}


FEEDBACK = _pack([
    ("billing", "Ledgerbeam overage discrepancy"), ("billing", "Ledgerbeam overage reconciliation"),
    ("reliability", "Spinwheel freeze persists"), ("reliability", "Spinwheel freeze restart"),
    ("privacy", "Vaultwipe optout inquiry"), ("privacy", "Vaultwipe optout submission"),
])
EVALUATION = _pack([
    ("billing", "Our Ledgerbeam overage doubled yesterday."),
    ("reliability", "We keep seeing a spinwheel freeze here."),
    ("privacy", "Who handles a vaultwipe optout?"),
    ("billing", "A duplicate invoice charge appeared."),
    ("reliability", "After deployment the worker crashes on startup."),
    ("privacy", "Please export my personal records under GDPR."),
    ("abstain", "Can you fold an origami sailboat?"),
    ("abstain", "Does anyone grow turnips?"),
])
REGRESSIVE = _pack([
    ("billing", "Origami sailboat event fee"), ("billing", "Origami sailboat invoice payment"),
])


def run():
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "app.sqlite"
        ledger = str(db) + ".governance.sqlite"
        engine = Engine(str(db))

        def serve():
            return [engine.ask("Classify ticket: " + row["text"])["answer"] for row in EVALUATION["examples"]]

        baseline = serve()
        candidate = evaluate_candidate(ledger, FEEDBACK, EVALUATION)
        unpromoted = serve()
        promote_candidate(ledger, candidate)
        promoted = serve()
        bad = evaluate_candidate(ledger, REGRESSIVE, EVALUATION)
        blocked = False
        try:
            promote_candidate(ledger, bad)
        except ValueError:
            blocked = True
        after_rejection = serve()
        rolled = rollback_candidate(ledger, expected=candidate["candidate"])
        after_rollback = serve()
        engine.close()
    rows = []
    for i, row in enumerate(EVALUATION["examples"]):
        rows.append({
            "input": "Classify ticket: " + row["text"], "expected": row["route"], "without": baseline[i],
            "trained_unpromoted": unpromoted[i], "with_promoted": promoted[i],
            "after_regression_rejection": after_rejection[i], "after_rollback": after_rollback[i],
        })
    before = sum(row["without"] == row["expected"] for row in rows)
    after = sum(row["with_promoted"] == row["expected"] for row in rows)
    passed = (
        before < after and unpromoted == baseline and blocked and after_rejection == promoted
        and rolled == BASE and after_rollback == baseline
        and before == candidate["incumbent_scores"]["correct"] and after == candidate["candidate_scores"]["correct"]
    )
    return {
        "case": "curated feedback through actual Classify ticket route",
        "training_feedback": FEEDBACK, "regressive_feedback": REGRESSIVE, "evaluation": EVALUATION,
        "candidate_evaluation": candidate, "regressive_evaluation": bad, "cases": rows,
        "without_correct": before, "with_correct": after, "total": len(rows),
        "after_rollback_correct": sum(row["after_rollback"] == row["expected"] for row in rows),
        "regressive_promotion_blocked": blocked, "pass": passed,
        "limits": "Synthetic labels and invented vocabulary. Eight held-out prompts also supply the promotion gate. "
                  "The serving replay verifies deployment behavior; it is not a second independent accuracy estimate. "
                  "Use a frozen real-world holdout and user-approved feedback before claiming product gains.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = run()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "learning.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"{report['without_correct']} -> {report['with_correct']} / {report['total']}, rollback {report['after_rollback_correct']}")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
