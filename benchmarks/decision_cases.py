"""Evaluate fixed synthetic support tickets against two offline routers."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from factory.decisions import MODEL_VERSION, TRAINING, Ticket, classify, literal_baseline


CASES = (
    ("billing", "My invoice has a duplicate charge"),
    ("billing", "Is there a tax adjustment on this month's receipt?"),
    ("billing", "Renewal went through twice; please reverse the payment."),
    ("billing", "The billing question concerns my subscription price."),
    ("billing", "I was billed twice for the same month."),
    ("billing", "Why does my card show a pending payment?"),
    ("reliability", "My downloads stall when the server is slow."),
    ("reliability", "Received 503 after the deployment this morning."),
    ("reliability", "The worker crashes on startup in our region."),
    ("reliability", "How can reliability improve after repeated downtime?"),
    ("reliability", "The spinning wheel never stops."),
    ("reliability", "Our API shows intermittent timeout messages."),
    ("privacy", "How long is the data retention period for this profile?"),
    ("privacy", "I withdraw consent to analytics on my personal records."),
    ("privacy", "What privacy policy covers profile erasure?"),
    ("privacy", "Please export my personal information under GDPR."),
    ("privacy", "I want to exercise my right to be forgotten."),
    ("privacy", "Erase my records and confirm deletion."),
    ("abstain", "Where can I buy a keyboard?"),
    ("abstain", "Invoice error on a privacy export; unclear which failed."),
    ("abstain", "Bonjour, je voudrais parler à quelqu'un."),
    ("abstain", "Do you support Android widgets?"),
    ("abstain", "I have both a billing and a reliability question."),
    ("abstain", "A colleague suggested contacting your team."),
)


def metrics(rows, field):
    routed = [row for row in rows if row[field] != "abstain"]
    unknown = [row for row in rows if row["expected"] == "abstain"]
    correct = sum(row[field] == row["expected"] for row in rows)
    return {
        "correct": correct, "total": len(rows), "accuracy": correct / len(rows),
        "routed": len(routed), "coverage": len(routed) / len(rows),
        "correct_among_routed": sum(row[field] == row["expected"] for row in routed),
        "abstained_on_expected_abstain": sum(row[field] == "abstain" for row in unknown),
        "expected_abstain": len(unknown),
    }


def evaluate():
    training = {text.casefold() for docs in TRAINING.values() for text in docs}
    rows = []
    for expected, prompt in CASES:
        if prompt.casefold() in training:
            raise ValueError("evaluation example duplicates a training example")
        ticket = Ticket(prompt)
        decision = classify(ticket)
        rows.append({
            "input": prompt, "expected": expected, "trained": decision.route,
            "literal": literal_baseline(ticket), "score": round(decision.score, 6),
            "matched_terms": decision.evidence,
        })
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": MODEL_VERSION,
        "method": "Exact-label comparison on a fixed synthetic regression set. Prior failures informed the revised training corpus. Scores are uncalibrated.",
        "train_count": len(training), "trained": metrics(rows, "trained"),
        "literal": metrics(rows, "literal"), "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = evaluate()
    args.output.mkdir(exist_ok=True, parents=True)
    path = args.output / "decision-report.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{path}: trained {report['trained']['correct']}/{len(CASES)}, literal {report['literal']['correct']}/{len(CASES)}")


if __name__ == "__main__":
    main()
