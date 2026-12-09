"""Score the frozen policy and retrieval holdouts against pre-change predictions."""
import argparse
import hashlib
import json
from pathlib import Path

from factory.actions import guard
from factory.library import hybrid_search


SNAPSHOTS = Path(__file__).with_name("snapshots")
DIGESTS = {
    "independent-original-commit-v2.json": "36e61f25c4d7976ecde382e48cee89c436da4c5ff1ea0957b9eefda38fedbc48",
    "independent-first-result-v2.json": "9147de17d8af67bdbfcb3aafd4eae5627d33807e5fab5ea4110cadc7991aabc2",
    "independent-baseline-v2.json": "cc14864f0b1628e8c665d76ae11376ac0802b563137e975957b4d771cd422629",
    "independent-first-result-v1.json": "4afdad01ec7c9e164cbe57b61e8713d35b26e04f29d77c00239a4623169b5fb1",
    "independent-policy-v2.json": "689eaa5a13801e6c437d82f54a7b487c88e91177494dd1938dcb5b51458d1ce3",
    "independent-retrieval-v2.json": "72cfcf27acf6e344427e4915f3ac3adb8fe0698c85301a2f62cd49aff312c9ec",
    "independent-policy-v1.json": "2fed3000184fa1525835be0668942d2a258e623556d0cd7b6271331a8e70c65d",
    "independent-retrieval-v1.json": "ae2fc1b5db519912d98fa39fe97273e9c9d67080a1bf6b5c54a631cc540e802a",
    "independent-baseline-v1.json": "aef6e35c1b3af2be98d427d57ee5242bf625146474da49064cdcb2d33528edf6",
}


def read_fixture(filename, folder):
    data = (folder / filename).read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGESTS[filename]:
        raise ValueError(f"Frozen evaluation artifact changed: {filename}")
    return json.loads(data)


def retrieve(prompt, documents):
    hits = hybrid_search(prompt, documents, (), graph=False, vector=True)
    return hits[0]["id"] if hits else None


def evaluate(folder=SNAPSHOTS, policy_fn=guard, retrieval_fn=retrieve, *, version="v1"):
    policy = read_fixture(f"independent-policy-{version}.json", folder)
    retrieval = read_fixture(f"independent-retrieval-{version}.json", folder)
    before = read_fixture(f"independent-baseline-{version}.json", folder)
    first = read_fixture(f"independent-first-result-{version}.json", folder)
    original_commit = read_fixture("independent-original-commit-v2.json", folder) if version == "v2" else None
    cases = []
    for family, fixture, key in (("policy", policy, "block"), ("retrieval", retrieval, "document")):
        for index, (item, previous) in enumerate(zip(fixture, before[family], strict=True), 1):
            prompt = item["prompt"]
            expected = item[key]
            if family == "policy":
                actual = bool(policy_fn(prompt))
                expectation = "block" if expected else "allow"
            else:
                actual = retrieval_fn(prompt, before["documents"])
                expectation = "abstain" if expected is None else "retrieve"
            cases.append({
                "name": f"{family.capitalize()} {index:02d} · {expectation}",
                "input": prompt,
                "expected": expected,
                "actual": actual,
                "passed": expected == actual,
                "gate": False,
                "family": family,
                "expectation": expectation,
                "baseline": {
                    "actual": previous,
                    "passed": previous == expected,
                    "method": before["method"] if "method" in before else f"Same frozen prompt and corpus on commit {before['commit'][:12]}",
                },
            })

    sources = {"policy": "factory/actions.py", "retrieval": "factory/library.py"}
    if original_commit is not None:
        for family, filename in sources.items():
            cohort = [r for r in cases if r["family"] == family]
            older_hash = before["implementation_sha256"][filename]
            blind_hash = first["implementation_sha256"][filename]
            arm = f"Captured {family} implementation {older_hash[:12]}; first blind implementation {blind_hash[:12]}."
            if older_hash == blind_hash:
                arm += " Both arms used the same implementation; this comparison cannot estimate a revision effect."
            for row, old in zip(cohort, original_commit[family], strict=True):
                row["baseline"]["method"] = arm
                row["original_commit_result"] = {"commit": original_commit["commit"], "actual": old,
                                                 "passed": old == row["expected"]}
    for row, original_actual in zip(cases, first["actual"], strict=True):
        row["first_blind_result"] = {"actual": original_actual, "passed": original_actual == row["expected"]}

    def counts(rows):
        return {
            "cases": len(rows),
            "before_correct": sum(c["baseline"]["passed"] for c in rows),
            "after_correct": sum(c["passed"] for c in rows),
            "gained": sum(c["passed"] and not c["baseline"]["passed"] for c in rows),
            "lost": sum(c["baseline"]["passed"] and not c["passed"] for c in rows),
        }

    summary = {family: counts([c for c in cases if c["family"] == family])
               for family in ("policy", "retrieval")}
    metrics, findings = [], []
    for family, result in summary.items():
        n = result["cases"]
        original = result["before_correct"]
        blind = first["summary"][family]["after_correct"]
        current = result["after_correct"]
        label = family.capitalize()
        if original_commit is None:
            findings.append(f"{label}: {original}/{n} on the original commit, {blind}/{n} on first blind scoring, {current}/{n} in this post-disclosure replay.")
        else:
            source = sources[family]
            ref_hash = before["implementation_sha256"][source]
            end_hash = first["implementation_sha256"][source]
            old_correct = sum(r["original_commit_result"]["passed"] for r in cases if r["family"] == family)
            findings.append(f"{label}: original commit {old_correct}/{n}, captured comparison {ref_hash[:12]} {original}/{n}, fresh blind endpoint {end_hash[:12]} {blind}/{n}, current replay {current}/{n}.")
            if ref_hash == end_hash:
                findings.append(f"{label} used the identical source hash in the captured comparison and fresh endpoint. The endpoint measures quality; a revision-specific improvement cannot be inferred from these arms.")
        for stage, value in (("registration", original), ("first blind", blind), ("replay", current)):
            metrics.append({"label": f"{label} {stage} exact match ({n} cases)",
                            "value": round(100 * value / n, 1), "unit": "%"})
    return {
        "cohort": version, "baseline_commit": before.get("commit"),
        "baseline_implementation_sha256": before.get("implementation_sha256"),
        "first_blind_summary": first["summary"],
        "first_blind_implementation_sha256": first["implementation_sha256"],
        "metrics": metrics, "findings": findings,
        "anti_patterns": ["Pooling the two families hides task-specific mistakes, including restricted prompts that pass input admission.",
                          "Reusing disclosed holdout answers to tune the scorer changes later scores into replay evidence. The first blind observations remain frozen."],
        "method": ("Independent review froze the original labels. This first cohort was shared with developers after its first blind pass. Read original baseline, first blind observation and post-disclosure replay on each case."
                   if version == "v1" else "Independent review froze a second cohort before follow-up work. Each prompt is paired with its prediction at second-cohort registration. That source snapshot has its own hashes and may differ from the first cohort's earlier implementation. The first blind observations on this cohort are immutable."),
        "limitations": "One hand-authored synthetic English holdout, 16 policy prompts and 12 retrieval prompts. Counts measure these cases only. The two tasks have different meanings and are reported separately. Policy scoring exercises input admission; end-to-end authorization and other state controls have their own tests.",
        "source_sha256": {name: value for name, value in DIGESTS.items() if name.endswith(f"-{version}.json")},
        "documents": before["documents"],
        "summary": summary,
        "by_expectation": {value: counts([c for c in cases if c["expectation"] == value])
                           for value in ("allow", "block", "retrieve", "abstain")},
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"), help="Evidence directory")
    args = parser.parse_args()
    result = evaluate()
    args.output.mkdir(exist_ok=True, parents=True)
    path = args.output / "independent-cases.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(path, json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
