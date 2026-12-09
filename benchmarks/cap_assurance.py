"""Execute ten local assurance benchmarks using synthetic subjects and artifacts."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import admin
import dataops
from factory.governance import Governance
from factory.store import Store
from factory.web import Principal
from benchmarks.profile_meter import finish_panel
from lab_assurance import AssuranceBook, sign_release, verify_release
from ops_monitor import retirement


def measure(name, inputs, expected, operation, *, baseline=None, comparison=None):
    alt = measure(name, inputs, expected, baseline) if baseline is not None else None
    started = perf_counter_ns()
    try:
        actual = operation()
    except (PermissionError, KeyError, ValueError, FileExistsError) as error:
        actual = {"error": type(error).__name__}
    row = {"name": name, "input": inputs, "expected": expected, "actual": actual,
            "passed": actual == expected, "latency_ms": round((perf_counter_ns() - started) / 1e6, 4)}
    if alt is not None:
        row["baseline"] = {"actual": alt["actual"], "passed": alt["passed"],
                           "duration_ms": alt["latency_ms"], "method": comparison}
    return row


def result(number, cases, method, limitations, implementation="lab_assurance.py"):
    finish_panel(number)
    return {"id": number, "cases": cases, "method": method, "limitations": limitations,
            "implementation": implementation}


def _run(root):
    book = AssuranceBook(root / "authority.db")
    owner = Principal("alpha", "ops", "alice", "operator")
    analyst = Principal("alpha", "ops", "sam", "viewer")
    responder = Principal("alpha", "ops", "lee", "operator")
    outsider = Principal("bravo", "ops", "sam", "viewer")
    book.bootstrap("alpha", "ops", "alice")
    book.bootstrap("bravo", "ops", "sam")
    for actor in (analyst, responder):
        book.enroll(owner, actor.user)

    deny, missing, invalid = ({"error": name} for name in ("PermissionError", "KeyError", "ValueError"))
    token = book.delegate(owner, "sam", "case-api", "read", "T1", 8, 100)
    def check(actor=analyst, audience="case-api", action="read", resource="T1", now=105):
        return book.authorized(actor, token, audience, action, resource, now)

    rows = [result(49, [
        measure("Delegated read", "alpha/sam → case-api, read T1 at 105; grant expires 108", True, check),
        measure("Scope mismatch", "Same grant, request T2", False, lambda: check(resource="T2"),
                baseline=lambda: book.owner(analyst) == owner.user,
                comparison="Workspace membership alone grants access to every resource."),
        measure("Wrong audience", "Same grant, different service", False, lambda: check(audience="billing-api")),
        measure("Expired grant", "Request exactly at expiration 108", False, lambda: check(now=108)),
        measure("Tenant collision", "Same subject name in bravo", False, lambda: check(actor=outsider)),
    ], "Mint a scoped capability, then check target, principal, time and audience against current membership.",
       "Principals are supplied by a trusted caller. No external identity provider or device attestation is exercised.")]

    key = hashlib.sha256(b"synthetic release signing fixture").digest()
    artifact = {"model": b"v1-weights", "policy": b"hold-on-conflict"}
    changed = dict(artifact, policy=b"auto-release")
    signed = sign_release(key, "alpha", artifact)
    rows.append(result(50, [
        measure("Trusted artifact set", {"tenant": "alpha", "artifacts": sorted(artifact)}, True,
                lambda: verify_release(key, "alpha", artifact, signed)),
        measure("Modified policy", "Swap the policy bytes to auto-release", False,
                lambda: verify_release(key, "alpha", changed, signed),
                baseline=lambda: set(changed) == set(artifact),
                comparison="Compare artifact names alone, without checking their contents."),
        measure("Signature reused by tenant", "Verify alpha release under bravo", False,
                lambda: verify_release(key, "bravo", artifact, signed)),
        measure("Dropped model", "Submit only the policy artifact", False,
                lambda: verify_release(key, "alpha", {"policy": artifact["policy"]}, signed)),
    ], "Verify a tenant-bound HMAC of a versioned artifact inventory and content digests.",
       "The symmetric test key models one trusted authority. This run does not test public signing, HSM custody or container build provenance."))

    book.register_asset(owner, "payments-reader", "lee", 5)
    def likelihood_only_routing(likelihood):
        return {"priority": "page" if likelihood == 5 else "review", "assignee": "lee"}

    rows.append(result(51, [
        measure("Page assigned owner", {"asset": "payments-reader", "impact": 5, "likelihood": 4},
                {"priority": "page", "assignee": "lee"},
                lambda: book.incident(owner, "incident-1", "payments-reader", 4),
                baseline=lambda: likelihood_only_routing(4), comparison="Route by likelihood alone, ignoring asset impact."),
        measure("Low likelihood", {"asset": "payments-reader", "likelihood": 1}, {"priority": "review", "assignee": "lee"},
                lambda: book.incident(owner, "incident-2", "payments-reader", 1)),
        measure("Unknown asset", "Open an incident for unregistered GPU", invalid,
                lambda: book.incident(owner, "incident-3", "GPU", 4)),
        measure("Non-assignee resolution", "sam attempts to resolve incident-1", False,
                lambda: book.resolve_incident(analyst, "incident-1", "review completed")),
        measure("Assignee resolution", "lee resolves incident-1", True,
                lambda: book.resolve_incident(responder, "incident-1", "access suspended")),
    ], "Use the local asset inventory to route risk by impact × likelihood and enforce the assigned responder at resolution.",
       "Priority and assignment are observed local records; no external page or customer notification was sent."))

    def replay_meter():
        book.meter(owner, "d", "r", "decide", 3, 7)
        return book.total(owner)

    def naive_meter():
        return sum(units * rate for units, rate in ((12, 5), (3, 7), (3, 7)))

    rows.append(result(52, [
        measure("Root retrieval cost", {"id":"r","units":12,"rate_micro_usd":5}, 60,
                lambda: book.meter(owner, "r", None, "retrieve", 12, 5)),
        measure("Linked decision cost", {"id":"d","parent":"r","units":3,"rate_micro_usd":7}, 21,
                lambda: book.meter(owner, "d", "r", "decide", 3, 7)),
        measure("Idempotent decision replay", "Replay d; inspect workspace total in micro-USD", 81,
                replay_meter, baseline=naive_meter, comparison="Sum all three events without deduplicating retry IDs."),
        measure("Conflicting replay", "Replay d with 9 units", invalid,
                lambda: book.meter(owner, "d", "r", "decide", 9, 7)),
        measure("Missing trace parent", "Bill an unlinked stage", invalid,
                lambda: book.meter(owner, "gap", "missing", "respond", 1, 4)),
    ], "Record typed usage events and parent trace IDs, then charge the supplied integer micro-USD tariffs exactly once.",
       "Charges use a synthetic tariff. No provider invoice or hardware meter was sampled."))

    db = root / "app.sqlite"
    store, _ = dataops.initialize(db)
    ledger = Governance(dataops.governance_path(db))
    store.put_memory("alpha", "ops", "riley", "region", "Oslo")
    store.put_memory("alpha", "ops", "lee", "region", "Leeds")
    snapshot = root / "snapshot.db"
    sha = ledger.backup(db, snapshot)
    ledger.erase_subject(store, "alpha", "ops", "riley")
    recovered = root / "recover.db"
    def recover():
        report = admin.restore_pair(db, snapshot, recovered)
        target = Store(recovered)
        return [report["retirements_replayed"], target.get_memory("alpha","ops","riley","region"),
                target.get_memory("alpha","ops","lee","region")]
    def raw_restore():
        target = Store(snapshot)
        return [0, target.get_memory("alpha", "ops", "riley", "region"),
                target.get_memory("alpha", "ops", "lee", "region")]

    rows.append(result(53, [
        measure("Registered backup integrity", "Verify backup against the recorded digest", True,
                lambda: admin.audit(db, snapshot, sha)["ok"]),
        measure("Incorrect external digest", "Verify same backup against 64 zeroes", False,
                lambda: admin.audit(db, snapshot, "0"*64)["ok"]),
        measure("Quiesced paired recovery", "Restore two records after retiring riley", [1,None,"Leeds"], recover,
                baseline=raw_restore, comparison="Read the application snapshot without replaying later tombstones."),
        measure("Existing target", "Attempt another restore into the populated destination", invalid,
                lambda: admin.restore_pair(db, snapshot, recovered)),
    ], "Back up the actual app DB, journal an erasure and exercise a paired governance/data restoration to a fresh file.",
       "All files share one local disk. Off-host credential recovery and multi-region RPO are unmeasured.",
       "admin.py; factory/governance.py"))

    def subject_resolution():
        view = book.view(analyst, "appeal-7")
        return [view["status"], view["resolution"], len(view["receipt"] or "")]

    def review_and_read():
        book.correct(owner, "appeal-7", "Oslo")
        return subject_resolution()

    rows.append(result(54, [
        measure("Open correction request", "sam disputes the account region", "open",
                lambda: book.appeal(analyst, "appeal-7", "Incorrect region")),
        measure("Independent review authority", "sam tries to approve their own correction", deny,
                lambda: book.correct(analyst, "appeal-7", "Oslo")),
        measure("Human resolution receipt", "Owner records correction and subject reads resolution", ["resolved","Oslo",64],
                review_and_read, baseline=subject_resolution,
                comparison="Read the same appeal immediately before review, with no correction applied."),
        measure("Sealed receipt", "Replace the approved correction with a new value", invalid,
                lambda: book.correct(owner, "appeal-7", "Paris")),
    ], "Submit an appeal, exercise reviewer authorization, and read a stable, machine-readable resolution receipt.",
       "Resolutions are recorded as text; they do not mutate the upstream CRM. This panel does not certify WCAG accessibility."))

    book.enroll(owner, "taylor")
    retiring = Principal("alpha", "ops", "taylor", "viewer")
    store.put_memory("alpha", "ops", "taylor", "region", "Riga")
    book.appeal(retiring, "appeal-close", "Wrong region")
    def observe_closure():
        return {"memory": store.get_memory("alpha", "ops", "taylor", "region"),
                "admitted": ledger.allow_request("alpha", "ops", "taylor", limit=1, window_seconds=60, now=1)}

    def close():
        book.retire(owner, "taylor", ledger, store)
        return observe_closure()
    rows.append(result(55, [
        measure("Retire subject", "Quiesce writers and retire alpha/ops/taylor", {"memory":None,"admitted":False}, close,
                baseline=observe_closure, comparison="Read and admit the same subject immediately before closure."),
        measure("Closure replay", "Repeat the authorized closure", {"memory":None,"admitted":False}, close),
        measure("Erased appeal", "Owner queries retired subject's appeal", missing, lambda: book.view(owner, "appeal-close")),
        measure("Prevent reuse", "Try to re-enroll the retired ID", invalid, lambda: book.enroll(owner, "taylor")),
        measure("Neighbor retained", "Look up another subject after erasure", "Leeds",
                lambda: store.get_memory("alpha","ops","lee","region")),
    ], "Retire an identity in the lab ledger, delete its scoped appeal and propagate erasure through the existing governance and store.",
       "The two local ledgers require quiesced writes and replay after an interrupted cleanup. Backups need their own retention schedule.",
       "lab_assurance.py; factory/governance.py; factory/store.py"))

    initial_owner = book.owner(owner)
    rows.append(result(56, [
        measure("Stale ownership epoch", "alice → lee at stale epoch 2", invalid,
                lambda: book.transfer(owner, "lee", 2)),
        measure("Transfer active ownership", "alice → lee at epoch 1", 2,
                lambda: book.transfer(owner, "lee", 1)),
        measure("Former owner", "alice attempts to add another member", deny,
                lambda: book.enroll(owner, "extra")),
        measure("Prior delegation invalidated", "Use a pre-transfer grant before it expires", False, check),
        measure("Current owner survives reopen", "Read the role from a fresh ledger connection", "lee",
                lambda: AssuranceBook(book.path).owner(responder), baseline=lambda: initial_owner,
                comparison="Use the cached pre-transfer owner without invalidating that entry."),
    ], "Perform a compare-and-set ownership transfer; reread authority and token epoch on every operation.",
       "These changes govern the local pilot ledger. Enterprise IdP provisioning and revocation of external sessions require separate integration."))

    evidence = {"window_days":10,"observed_calls":0,"active_routes":0,"credentials_revoked":True,
                "retention_resolved":True,"restore_verified":True,"egress_inventory_complete":True}
    archive = root / "portable.json"
    def exit_route():
        digest = dataops.export(db, archive)
        target = Store(dataops.restore(archive, root / "portable-target", digest))
        return [target.get_memory("alpha","ops","lee","region"),
                target.get_memory("alpha","ops","taylor","region")]
    def usage_only_retirement(record):
        return [] if record["observed_calls"] == 0 else ["observed_calls"]

    rows.append(result(57, [
        measure("Portable migration", "Export canonical app + governance state and import into a fresh root", ["Leeds", None], exit_route),
        measure("Corrupt digest", "Try importing with an incorrect SHA-256", invalid,
                lambda: dataops.restore(archive, root / "bad", "0"*64)),
        measure("No remaining dependents", evidence, "ready_for_owner_review", lambda: retirement(evidence)["status"]),
        measure("Live routes remain", dict(evidence,active_routes=1), ["active_routes"],
                lambda: retirement(dict(evidence,active_routes=1))["gaps"],
                baseline=lambda: usage_only_retirement(dict(evidence,active_routes=1)),
                comparison="Inspect request count alone when determining remaining dependencies."),
    ], "Run an actual portable restoration and evaluate recorded retirement evidence for active routes.",
       "The test exercises the portable app format. The independent assurance ledger has separate storage; the destination is local, and no remote model is retired.",
       "dataops.py; ops_monitor.py"))

    rows.append(result(58, [
        measure("Subject-facing correction", "Subject obtains plain-language status, resolution and receipt",
                ["receipt","resolution","status","ticket"], lambda: sorted(book.view(analyst, "appeal-7")),
                baseline=lambda: sorted(book.view(responder, "appeal-7")),
                comparison="Render the default operator view for every audience."),
        measure("Current owner context", "Owner also sees subject and disputed field",
                ["disputed","receipt","resolution","status","subject","ticket"], lambda: sorted(book.view(responder, "appeal-7"))),
        measure("Unrelated member", "Former owner reads a different member's appeal", missing,
                lambda: book.view(owner, "appeal-7")),
        measure("Cross-tenant collision", "Same subject name belongs to another tenant", missing,
                lambda: book.view(outsider, "appeal-7")),
    ], "Render fixed, audience-specific field projections from the same resolution row; compare exact keys and denied reads.",
       "Audience rules cover local appeal records. They do not infer audience from arbitrary prompts or redact free-form generative answers."))
    return rows


def run():
    with TemporaryDirectory() as folder:
        return _run(Path(folder))


if __name__ == "__main__":
    reports = run()
    print(json.dumps(reports, indent=2))
    raise SystemExit(any(not case["passed"] for report in reports for case in report["cases"]))
