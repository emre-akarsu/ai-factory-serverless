"""Exercise local privacy controls and record which evidence requires an external owner."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

import admin
from factory.governance import Governance
from factory.library import Library
from factory.store import Store
from factory.web import Service
from privacy_maintenance import sweep


def check(name, inputs, expected, actual, framework):
    return {"name": name, "input": inputs, "expected": expected, "actual": actual,
            "passed": expected == actual, "framework": framework}


def service_cases(root):
    # Reuse a subject ID across applications and tenants to catch omitted predicates.
    scopes = [("north", "support", "sam"), ("south", "support", "sam"),
              ("north", "finance", "sam"), ("north", "support", "lee")]
    regions = ["Oslo", "Lima", "Accra", "Dublin"]
    tokens = [secrets.token_urlsafe(24) for _ in scopes]
    entries = [{"tenant": t, "app": a, "user": u, "role": "operator",
                "token_sha256": sha256(token.encode()).hexdigest()}
               for (t, a, u), token in zip(scopes, tokens, strict=True)]
    registry = root / "principals.json"
    registry.write_text(json.dumps({"version": 1, "principals": entries}))
    db = root / "app.sqlite"
    settings = {"FACTORY_PRINCIPALS_FILE": str(registry),
                "FACTORY_MANIFEST": str(Path(__file__).resolve().parents[1] / "app.json")}
    with patch.dict("os.environ", settings):
        service = Service(db, "", "north", "support")

    def ask(token, prompt):
        status, _, payload = service.dispatch("/v1/ask", json.dumps({"prompt": prompt}).encode(),
                                               {"authorization": [b"Bearer " + token.encode()]})
        return status, json.loads(payload)

    try:
        writes = [ask(token, "Remember my region is " + region)[0]
                  for token, region in zip(tokens, regions, strict=True)]
        reads = [ask(token, "What is my region?")[1].get("answer") for token in tokens]
        rows = [check("Scope follows the authenticated credential",
                      {"tenant_app_subject": scopes, "regions": regions, "query": "What is my region?"},
                      {"writes": [200] * 4, "answers": [f"Your saved region is {r}." for r in regions]},
                      {"writes": writes, "answers": reads}, "GDPR Art. 25(2), 32(1)(b)")]

        prompt = "Who owns Orion?"
        status, explanation = ask(tokens[0], prompt)
        trace = explanation.get("trace", [])
        rows.append(check("Answer has an observable verification path",
                          {"query": prompt, "scope": scopes[0]},
                          {"status": 200, "sources": ["tamsin", "orion"], "verified": True},
                          {"status": status, "sources": explanation.get("citations"), "verified": "verified" in trace},
                          "NIST AI RMF 1.0 MEASURE 2.8"))
        rows[-1]["observation"] = {"trace": trace}
        with closing(sqlite3.connect(db)) as conn:
            event, metrics = conn.execute(
                "SELECT event,details FROM audit_log WHERE tenant=? AND app=? AND subject=? ORDER BY id DESC LIMIT 1",
                scopes[0]).fetchone()
        fields = json.loads(metrics)
        rows.append(check("Audit payload contains only the documented metrics",
                          {"query": prompt, "location": "audit_log.details for the last request"},
                          {"event": "ask", "keys": ["blocked", "cache_hit", "latency_ms", "steps"],
                           "scalars_only": True, "steps_match_trace": True},
                          {"event": event, "keys": sorted(fields),
                           "scalars_only": all(type(v) in (int, float, bool) for v in fields.values()),
                           "steps_match_trace": fields.get("steps") == len(trace)}, "GDPR Art. 5(1)(c), 25"))

        snapshot = root / "before-retirement.sqlite"
        service.governance.backup(db, snapshot)
        with closing(sqlite3.connect(f"{snapshot.as_uri()}?mode=ro", uri=True)) as raw:
            old = raw.execute(
                "SELECT value FROM memory WHERE tenant=? AND app=? AND subject=? AND key='region'",
                scopes[0]).fetchone()
        before = json.loads(old[0]) if old else None
        service.governance.erase_subject(service.engine.store, *scopes[0])
        target = root / "recovered.sqlite"
        receipt = admin.restore_pair(db, snapshot, target)
        recovered = Store(target)
        restored = [recovered.get_memory(*scope, "region") for scope in scopes]
        audit = admin.audit(target)
        admitted = Governance(str(target) + ".governance.sqlite").allow_request(
            *scopes[0], limit=60, window_seconds=60)
        rows.append(check("Retirement survives restoration of an older snapshot",
                          {"operation": "retire then restore with protected ledger", "retired": scopes[0],
                           "other_scopes": scopes[1:]},
                          {"old_snapshot": "Oslo", "restored_regions": [None, *regions[1:]],
                           "retirements_replayed": 1, "re_admitted": False, "subject_tables_with_retired_rows": []},
                          {"old_snapshot": before, "restored_regions": restored,
                           "retirements_replayed": receipt["retirements_replayed"], "re_admitted": admitted,
                           "subject_tables_with_retired_rows": audit["tables_with_retired_rows"]},
                          "GDPR Art. 17, 32(1)(c)"))
        rows[-1]["observation"] = {"audited_tables": audit["subject_tables_checked"]}
        return rows
    finally:
        service.engine.close()


def retention_case(root):
    db = root / "retention.sqlite"
    early, cutoff = 1000, 1000 + 30 * 86400
    victim, adjacent = ("north", "support", "sam"), ("south", "support", "sam")
    store = Store(db)
    lib = Library(store, clock=lambda: early)
    for scope in [victim, adjacent]:
        lib.invoke(*scope, "Add document old: First policy.")
        lib.invoke(*scope, "Add document active: Current policy.")
        lib.invoke(*scope, "Link documents old dependency active")
    lib.clock = lambda: early + 50
    lib.invoke(*victim, "Add document active: Revised current policy.")
    with patch("factory.store.time.time", return_value=early):
        store.put_cache(*victim, "derived", "reply", 31 * 86400)
        store.put_cache(*adjacent, "other", "reply", 31 * 86400)
        store.put_cache("north", "support", "lee", "ttl", "reply", 30 * 86400)
    preview = sweep(db, "north", "support", clock=lambda: cutoff)
    applied = sweep(db, "north", "support", apply=True, clock=lambda: cutoff)
    repeated = sweep(db, "north", "support", apply=True, clock=lambda: cutoff)
    with closing(sqlite3.connect(db)) as conn:
        # Reading the tables directly avoids initiating the library's independent access-time purge.
        docs = conn.execute("SELECT slug FROM library_documents WHERE tenant='north' ORDER BY slug").fetchall()
        adjacent_docs = conn.execute("SELECT count(*) FROM library_documents WHERE tenant='south'").fetchone()[0]
        adjacent_cache = conn.execute("SELECT count(*) FROM cache WHERE tenant='south'").fetchone()[0]
    counts = {"cache": 2, "library_documents": 1, "library_edges": 1}
    return check("Expiry sweep while the application is idle",
                 {"tenant": "north", "app": "support", "deadline_seconds": 30 * 86400,
                  "fixture": "Two tenants, two linked sources, cached reply, unrelated subject's expiring cache"},
                 {"preview": counts, "applied": counts, "second_sweep": 0, "remaining_sources": ["active"],
                  "adjacent_sources": 2, "adjacent_cache_entries": 1},
                 {"preview": preview["matched_rows"], "applied": applied["matched_rows"],
                  "second_sweep": sum(repeated["matched_rows"].values()), "remaining_sources": [r[0] for r in docs],
                  "adjacent_sources": adjacent_docs, "adjacent_cache_entries": adjacent_cache},
                 "GDPR Art. 5(1)(e), 25")


REVIEW = [
    ("Lawful basis and notices", "Controller", "GDPR Arts. 6, 12–14", "Purpose and lawful basis per app, current published notice and evidence of delivery."),
    ("Operational rights requests", "Controller and support lead", "GDPR Arts. 12, 15–18, 20", "Identity verification, request workflow, exception decisions and dated closure records."),
    ("Processors and international transfers", "Controller and procurement", "GDPR Arts. 28, 44–49", "Signed processor terms, subprocessors, processing locations and transfer mechanism where applicable."),
    ("Retention across systems", "Service owner", "GDPR Arts. 5(1)(e), 17", "Purpose-specific deadlines, scheduler receipts, log and backup expiry, and legal-hold handling."),
    ("Risk and incident readiness", "Security and privacy leads", "GDPR Arts. 30, 32–35", "Applicable processing inventory, risk and DPIA decisions, operating control evidence and a timed breach-response exercise."),
    ("Production operating evidence", "Platform owner", "NIST CSF 2.0 Govern and Recover", "Identity lifecycle, encryption/key controls, monitored incident response and production recovery drill."),
]


def run():
    with TemporaryDirectory(prefix="factory-privacy-") as work:
        root = Path(work)
        rows = service_cases(root) + [retention_case(root)]
    for title, owner, framework, evidence in REVIEW:
        rows.append({"name": title, "input": {"owner": owner, "framework": framework},
                     "expected": evidence, "actual": "External evidence pending review", "passed": None})
    return {"cases": rows, "scope": "Synthetic subjects, local credential registry, SQLite, quiesced recovery.",
            "limitations": "Control mappings guide review. Organizational and provider controls need independent evidence."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    result = run()
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / "privacy-readiness.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed = sum(row["passed"] is True for row in result["cases"])
    scored = sum(row["passed"] is not None for row in result["cases"])
    print(f"{passed}/{scored} local privacy controls passed; {len(result['cases']) - scored} evidence reviews pending")
    return int(passed != scored)


if __name__ == "__main__":
    raise SystemExit(main())
