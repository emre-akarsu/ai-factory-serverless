"""Local paired checks for the scheduled CRM preview connector. No outbound I/O."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import tempfile
from unittest.mock import patch

from connector_worker import Worker


SCENARIOS = {
    "revocation": ("grant northstar for 60s, enqueue E at 102, revoke at 101, drain at 102",
                   "denied", "Keep the authorization obtained at enqueue, ignoring the intervening revocation."),
    "deadline": ("grant northstar for 1s, enqueue E at 102, drain at 102",
                 "denied", "Keep an unexpired authorization in the scheduler until delivery."),
    "timer": ("grant northstar for 60s, enqueue E at 102, drain at 100",
              0, "Deliver immediately by dropping the caller's due time."),
    "replay": ("submit the same E twice at 100, drain after process reopen",
               1, "Assign a fresh event ID to the redelivery. Count acknowledged previews."),
    "rotation": ("grant at 100, enqueue E, rotate both broker and verifier keys, drain",
                 "previewed", "Use the old credential cached at enqueue against the rotated connector verifier."),
}


def observe(directory, name, enabled):
    scope = ("demo", "ops", "operator")
    now = [100]
    location = directory / (name + ("-on" if enabled else "-off"))
    def open_worker():
        return Worker(location, scope, clock=lambda: now[0])
    worker = open_worker()
    ttl = 1 if name == "deadline" and enabled else 60
    grant = worker.grant("northstar", ttl)
    due = 102 if name in ("revocation", "deadline", "timer") else 100
    if name == "timer" and not enabled:
        due = 100
    worker.enqueue("E", grant, "northstar", "pilot", due)
    if name == "revocation":
        now[0] = 101
        if enabled:
            worker.revoke(grant)
    if name in ("revocation", "deadline"):
        now[0] = 102
    if name == "replay":
        worker.enqueue("E" if enabled else "E-redelivery", grant, "northstar", "pilot", due)
    if name == "rotation":
        new = secrets.token_urlsafe(32)
        os.environ["FACTORY_CRM_PREVIEW_ACCEPT_SHA256"] = sha256(new.encode()).hexdigest()
        if enabled:
            os.environ["FACTORY_CRM_PREVIEW_SECRET"] = new
    result = open_worker().drain()
    return len(result) if name in ("timer", "replay") else result[0]["status"]


def evaluate():
    cases = []
    with tempfile.TemporaryDirectory() as temp:
        for name, (inputs, expected, comparator) in SCENARIOS.items():
            results = []
            for enabled in (True, False):
                key = secrets.token_urlsafe(32)
                with patch.dict(os.environ, {"FACTORY_CRM_PREVIEW_SECRET": key,
                                "FACTORY_CRM_PREVIEW_ACCEPT_SHA256": sha256(key.encode()).hexdigest()}):
                    results.append(observe(Path(temp), name, enabled))
            cases.append({"case": name, "input": inputs, "scope": ["demo", "ops", "operator"],
                          "target": {"account": "northstar", "stage": "pilot"}, "expected": expected,
                          "enabled": results[0], "reduced": results[1], "reduced_behavior": comparator,
                          "enabled_pass": results[0] == expected, "reduced_pass": results[1] == expected})
    return {"cases": cases, "method": "Separate fresh local databases per arm. Seconds are synthetic UTC epoch "
            "seconds. Each enabled arm and reduced input/credential policy routes through the real worker. "
            "No upstream CRM, signed webhook, autonomous scheduler or external secret vault is involved.",
            "passed": all(c["enabled_pass"] and not c["reduced_pass"] for c in cases)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    data = evaluate()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "connector-cases.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"{sum(r['enabled_pass'] for r in data['cases'])}/{len(data['cases'])} enabled cases passed")
    raise SystemExit(0 if data["passed"] else 1)
