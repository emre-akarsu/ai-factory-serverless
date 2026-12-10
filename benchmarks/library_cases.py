"""Paired lexical and hybrid retrieval benchmark on public synthetic paraphrases."""
import argparse
import hashlib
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
    snapshots = Path(__file__).with_name("snapshots")
    registration = (snapshots / "library-query-registration.json").read_bytes()
    incumbent = json.loads((snapshots / "library-before-gap-fix.json").read_text())
    if hashlib.sha256(registration).hexdigest() != incumbent["followup_sha256"]:
        raise ValueError("Retrieval follow-up registration differs from the pre-change snapshot")

    original = [{"prompt": prompt, "expected": target, "cohort": "original"} for prompt, target in CASES]
    followup = [dict(row, cohort="followup") for row in json.loads(registration)["cases"]]
    rows = original + followup
    if len(incumbent["top_1"]) != len(rows) or set(incumbent["top_1"]) != {r["prompt"] for r in rows}:
        raise ValueError("Incumbent evidence does not cover the registered prompts")
    for result in rows:
        prompt = result["prompt"]
        result["previous_hybrid"] = incumbent["top_1"][prompt]
        for mode in ("lexical", "hybrid"):
            hits = hybrid_search(prompt, DOCS, (), graph=False, vector=(mode == "hybrid"))
            result[mode] = hits[0]["id"] if hits else None
            if mode == "hybrid":
                result["matched_concepts"] = hits[0].get("concepts", []) if hits else []

    def scores(cohort):
        return {mode: sum(row[mode] == row["expected"] for row in cohort)
                for mode in ("lexical", "previous_hybrid", "hybrid")}

    return {
        "method": "Top-1 document or explicit abstention on seven fixed English documents, scored "
                  "against the same expectations for lexical, previous hybrid and current hybrid.",
        "limits": "Developer-authored synthetic corpus. The original miss informed the revision. "
                  "Follow-up labels and incumbent outputs were frozen before the change on the same corpus. "
                  "Real traffic, other languages, and other corpora require independent evaluation.",
        "incumbent_revision": incumbent["source_revision"],
        "registration_sha256": incumbent["followup_sha256"],
        "cases": rows, "documents": DOCS, "scores": scores(rows), "total": len(rows),
        "cohorts": {name: {"total": len(items), "scores": scores(items)}
                    for name, items in (("original", original), ("followup", followup))},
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
