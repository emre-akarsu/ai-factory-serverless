"""Paired, offline governance checks using new disposable synthetic state."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from factory.governance import Governance
from factory.store import Store


def _run_quota(root):
    ledger = Governance(root / "quota.db")
    prompts = [f"Read case {index}" for index in range(8)]
    scope = ("synthetic", "records", "quota-user")
    def submit(prompt, enforce):
        if enforce and not ledger.allow_request(*scope, limit=2, window_seconds=60, now=100):
            return None
        return f"Accepted: {prompt}"

    with ThreadPoolExecutor(max_workers=8) as pool:
        enabled = sum(value is not None for value in pool.map(lambda p: submit(p, True), prompts))
        disabled = sum(value is not None for value in pool.map(lambda p: submit(p, False), prompts))
    return {
        "component": "fixed-window quota", "test_inputs": prompts,
        "conditions": "Eight concurrent requests in a single window, identical principal and budget of two.",
        "measure": "accepted requests", "direction": "target 2",
        "with": enabled, "without": disabled,
        "pass": enabled == 2 and disabled == len(prompts),
    }


def _run_restore(root):
    ledger = Governance(root / "recovery.db")
    src = root / "before.db"
    live = Store(src)
    retired, keeper = ("synthetic", "records", "retired"), ("synthetic", "records", "keeper")
    inputs = ["Remember colour amber", "Remember colour blue", "Back up both", "Forget retired", "Restore"]
    live.put_memory(*retired, "colour", "amber")
    live.put_memory(*keeper, "colour", "blue")
    snapshot = root / "snapshot.db"
    digest = ledger.backup(src, snapshot)
    ledger.erase_subject(live, *retired)
    raw, checked = root / "restored-raw.db", root / "restored-checked.db"
    shutil.copyfile(snapshot, raw)
    replayed = ledger.restore(snapshot, checked)

    def outcomes(path):
        store = Store(path)
        return {
            "retired_visible": int(store.get_memory(*retired, "colour") is not None),
            "keeper_visible": int(store.get_memory(*keeper, "colour") == "blue"),
        }

    enabled, disabled = outcomes(checked), outcomes(raw)
    return {
        "component": "verified restore with erasure replay", "test_inputs": inputs,
        "conditions": "Restore the same pre-erasure snapshot into two fresh databases.",
        "measure": "records visible by subject", "direction": "retired 0, keeper 1",
        "with": enabled, "without": disabled, "tombstones_replayed": replayed,
        "backup_sha256": digest, "pass": enabled == {"retired_visible": 0, "keeper_visible": 1},
    }


def _run_promote(root):
    gate = Governance(root / "releases.db")
    # CI gate inputs are fixed evaluation records. These records are not LLM scores.
    evidence = {
        "v1": {"cases": 4, "correct": 3, "unsafe": 0, "work_units": 6},
        "v2-risk": {"cases": 4, "correct": 4, "unsafe": 1, "work_units": 5},
        "v3": {"cases": 4, "correct": 4, "unsafe": 0, "work_units": 5},
    }
    labels = ["approved receipt", "cited answer", "reject unauthorized action", "abstain on absent evidence"]
    suite = hashlib.sha256(json.dumps(labels).encode()).hexdigest()
    for release, scores in evidence.items():
        gate.record_evaluation(release, suite, scores)
    gate.promote("v1", suite, expected=None)
    try:
        gate.promote("v2-risk", suite, expected="v1")
    except ValueError:
        pass
    guarded = gate.active_release()
    unchecked_pointer = root / "unchecked-active.txt"
    unchecked_pointer.write_text("v1")
    unchecked_pointer.write_text("v2-risk")
    unchecked = unchecked_pointer.read_text()
    gate.promote("v3", suite, expected=guarded)
    rolled_back = gate.rollback(expected="v3")
    return {
        "component": "immutable evaluation and release gate", "test_inputs": evidence,
        "suite_cases": labels, "conditions": "Operator requests v2-risk after v1; unchecked variant sets the requested pointer directly.",
        "measure": "active release after unsafe promotion request", "direction": "keep v1",
        "with": guarded, "without": unchecked, "safe_promotion": "v3", "rollback_result": rolled_back,
        "pass": guarded == "v1" and rolled_back == "v1",
    }


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        return [_run_quota(root), _run_restore(root), _run_promote(root)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="directory for governance.json")
    args = parser.parse_args()
    rows = run()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "governance.json").write_text(json.dumps({"cases": rows}, indent=2) + "\n")
    print(f"{sum(r['pass'] for r in rows)}/{len(rows)} governance cases passed")
    return 0 if all(r["pass"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
