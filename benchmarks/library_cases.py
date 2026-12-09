"""Paired lexical and hybrid retrieval benchmark on public synthetic paraphrases."""
import argparse
import json
from pathlib import Path

from factory.library import hybrid_search


DOCS = (
    {"id": "refund", "text": "Reimbursement takes seven business days."},
    {"id": "retention", "text": "Retention is limited to thirty days."},
    {"id": "duty", "text": "The duty engineer follows the Indigo handbook."},
    {"id": "proof", "text": "Payment confirmation is issued at checkout."},
    {"id": "erase", "text": "Erasure requires approval from the subject."},
    {"id": "availability", "text": "An outage triggers the Magenta procedure."},
    {"id": "noise", "text": "A money order can be sent in the mail; back offices print customer notices."},
)
CASES = (
    ("When can I get my money back?", "refund"),
    ("How long are logs kept?", "retention"),
    ("Who to page after midnight?", "duty"),
    ("Need a proof of purchase", "proof"),
    ("How do I remove permanently?", "erase"),
    ("Which playbook if offline?", "availability"),
    ("Where can I obtain a reimbursement?", "refund"),
    ("What does the Indigo handbook cover?", "duty"),
    ("Quasars emit radiation.", None),
    ("How do I reclaim an overpayment?", "refund"),
)


def evaluate():
    rows = []
    for prompt, expected in CASES:
        result = {"prompt": prompt, "expected": expected}
        for mode in ("lexical", "hybrid"):
            hits = hybrid_search(prompt, DOCS, (), graph=False, vector=(mode == "hybrid"))
            result[mode] = hits[0]["id"] if hits else None
            if mode == "hybrid":
                result["matched_concepts"] = hits[0].get("concepts", []) if hits else []
        rows.append(result)
    return {
        "method": "Top-1 document or explicit empty retrieval on a small fixed, hand-authored English set.",
        "cases": rows, "documents": DOCS,
        "scores": {mode: sum(row[mode] == row["expected"] for row in rows) for mode in ("lexical", "hybrid")},
        "total": len(rows),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    report = evaluate()
    args.output.mkdir(exist_ok=True, parents=True)
    path = args.output / "library-report.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(path, report["scores"], "of", report["total"])
