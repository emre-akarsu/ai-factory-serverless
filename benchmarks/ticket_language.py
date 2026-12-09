"""Replay registered developer-visible language probes against both immutable ticket corpora."""
import argparse
import hashlib
import json
from pathlib import Path

from factory.decisions import LEGACY_TRAINING, LEGACY_VERSION, MODEL_VERSION, Ticket, classify, classify_with_model, train_model

FIXTURE = Path(__file__).parent / "snapshots" / "ticket-language-registration.json"


def evaluate():
    content = FIXTURE.read_bytes()
    fixture = json.loads(content)
    old_model = train_model(LEGACY_TRAINING)
    cases = []
    for row in fixture["cases"]:
        ticket = Ticket(row["prompt"])
        previous = classify_with_model(ticket, old_model, version=LEGACY_VERSION).route
        if previous != row["previous_route"]:
            raise ValueError("Legacy prediction differs from the frozen registration")
        decision = classify(ticket)
        expected = row["expected"]
        cases.append({
            "name": row["prompt"], "input": row["prompt"], "expected": expected,
            "actual": decision.route, "passed": decision.route == expected, "gate": False,
            "baseline": {"actual": previous, "passed": previous == expected, "method": LEGACY_VERSION},
            "detail": {"evidence": decision.evidence, "uncalibrated_score": decision.score},
        })
    return {"cases": cases, "model": MODEL_VERSION, "baseline": LEGACY_VERSION,
            "fixture_sha256": hashlib.sha256(content).hexdigest(),
            "scope": fixture["description"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = evaluate()
    args.output.mkdir(exist_ok=True, parents=True)
    (args.output / "ticket-language.json").write_text(json.dumps(report, indent=2) + "\n")
    rows = report["cases"]
    print(f"Ticket language: {sum(c['passed'] for c in rows)}/{len(rows)}, "
          f"previous {sum(c['baseline']['passed'] for c in rows)}/{len(rows)}")


if __name__ == "__main__":
    main()
