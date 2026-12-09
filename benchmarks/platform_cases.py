"""Run paired local fault/ablation scenarios against fresh synthetic SQLite data."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from factory import control
from factory.control import Control
from factory.store import Store


SCOPE = ("example", "support", "operator")
DRAFT = "Dry run set CRM account northstar stage pilot"
RUN = "Run next approved job"
READ = "Show CRM account northstar"


def _staged(api):
    draft = api.invoke(*SCOPE, DRAFT)
    api.invoke(*SCOPE, "Approve proposal " + draft["proposal"])
    return draft["proposal"]


def _case(case_id, component, inputs, expected, enabled, reduced, baseline):
    return dict(id=case_id, component=component, inputs=inputs, expected=expected,
                enabled=enabled, reduced=reduced, baseline=baseline,
                enabled_pass=enabled == expected, reduced_pass=reduced == expected)


def _trials(folder):
    # Each comparison receives fresh data. Faults below only touch temporary files.
    def fresh(name):
        db = folder / (name + ".sqlite")
        return db, Control(Store(db))

    _, gated = fresh("dry")
    draft = gated.invoke(*SCOPE, DRAFT)
    gated.invoke(*SCOPE, RUN)
    dry_result = gated.invoke(*SCOPE, READ)["account"]
    _, direct = fresh("direct")
    direct.invoke(*SCOPE, DRAFT)
    direct.invoke(*SCOPE, "Approve proposal " + draft["proposal"])
    direct.invoke(*SCOPE, RUN)
    direct_result = direct.invoke(*SCOPE, READ)["account"]
    yield _case("no-unapproved-effect", "Human approval", [DRAFT, RUN, READ], None,
                dry_result, direct_result, "Adapter auto-approves each dry run.")

    tamper_results = []
    for enabled in (True, False):
        _, service = fresh("frozen" if enabled else "unbound")
        fingerprint = control._fingerprint
        def unbound(scope, account, stage, version):
            return fingerprint(scope, account, "", version)
        with patch.object(control, "_fingerprint", fingerprint if enabled else unbound):
            key = _staged(service)
            with closing(service.store._connect()) as conn, conn:
                conn.execute("UPDATE factory_proposals SET stage='closed' WHERE digest=?", (key,))
            service.invoke(*SCOPE, RUN)
            tamper_results.append(service.invoke(*SCOPE, READ)["account"])
    yield _case("reject-changed-stage", "Payload-bound approval",
                [DRAFT, "Approve proposal <returned hash>", "fixture changes stage to closed", RUN, READ],
                None, *tamper_results, "Fingerprint omits the stage field, all other logic identical.")

    queue_results = []
    for enabled in (True, False):
        db, service = fresh("durable" if enabled else "volatile")
        draft = service.invoke(*SCOPE, DRAFT)
        if enabled:
            service.invoke(*SCOPE, "Approve proposal " + draft["proposal"])
        else:
            # The baseline acknowledges into a process-local buffer, then restarts.
            pending = [draft["proposal"]]
            del pending
        restarted = Control(Store(db))
        restarted.invoke(*SCOPE, RUN)
        queue_results.append(restarted.account(*SCOPE, "northstar"))
    yield _case("reopen-approved-queue", "Durable outbox",
                [DRAFT, "Approve proposal <returned hash>", "restart before drain", RUN, READ],
                {"account":"northstar","stage":"pilot","version":1}, *queue_results,
                "Approved work lives only in the first process's buffer.")

    crash_results = []
    for enabled in (True, False):
        db, service = fresh("atomic" if enabled else "split")
        digest = _staged(service)
        def interrupt(conn, scope, data):
            if not enabled:
                conn.commit()
            raise InterruptedError("injected just before receipt write")
        try:
            with patch.object(control, "_store_object", interrupt):
                service.invoke(*SCOPE, RUN)
        except InterruptedError:
            pass
        reopened = Control(Store(db))
        reopened.invoke(*SCOPE, RUN)
        reopened.invoke(*SCOPE, "Approve proposal " + digest)
        reopened.invoke(*SCOPE, RUN)
        record = reopened.account(*SCOPE, "northstar")
        crash_results.append({"version": record["version"], "receipt": bool(reopened.receipt(*SCOPE,digest))})
    yield _case("recover-mid-effect-and-replay", "Atomic effect and receipt",
                [DRAFT, "Approve proposal <returned hash>", RUN, "interrupt before receipt write",
                 "restart", RUN, "Approve proposal <same hash>", RUN, "Show receipt <returned hash>"],
                {"version":1,"receipt":True}, *crash_results,
                "The CRM effect commits directly before the injected fault.")

    db, service = fresh("blobs")
    body = b"Approval summary 12"
    digest = service.put_object(*SCOPE, body)
    persistent = Control(Store(db)).get_object(*SCOPE, digest)
    # Same bytes, same address, object kept only in process memory in baseline.
    volatile = {digest:body}
    volatile.clear()
    yield _case("recover-scope-object", "Persistent object storage",
                ["Put bytes: Approval summary 12", "restart", "Get object <returned sha256>"],
                body.decode(), persistent.decode(), volatile.get(digest),
                "Process-memory object map is replaced on restart.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as folder:
        cases = list(_trials(Path(folder)))
    summary = {"scenarios":len(cases), "enabled_pass":sum(r["enabled_pass"] for r in cases),
               "reduced_pass":sum(r["reduced_pass"] for r in cases)}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "platform-cases.json").write_text(json.dumps({"summary": summary, "cases":cases},indent=2)+"\n")
    lines = ["# Approval and recovery benchmark", "",
             f"Full implementation passed {summary['enabled_pass']}/{len(cases)} synthetic checks. "
             f"Reduced alternatives passed {summary['reduced_pass']}/{len(cases)}.", "",
             "The inputs exercise the local command dispatcher plus explicit storage and fault hooks. "
             "The reduced variants are controlled fault models on disposable data. "
             "These functional results do not estimate production failure rates or remote CRM delivery guarantees.", "",
             "| Case | Component | Full | Reduced |", "|---|---|---|---|"]
    def status(value):
        return "pass" if value else "fail"
    for row in cases:
        lines.append(f"| {row['id']} | {row['component']} | {status(row['enabled_pass'])} | {status(row['reduced_pass'])} |")
    for row in cases:
        lines.extend(["", "## "+row["id"], "", "Reduced variant: "+row["baseline"], "",
            *[f"{i}. {prompt}" for i,prompt in enumerate(row["inputs"],1)], "",
            "Expected `"+json.dumps(row["expected"],sort_keys=True)+"`. Full `"+
            json.dumps(row["enabled"],sort_keys=True)+"`. Reduced `"+
            json.dumps(row["reduced"],sort_keys=True)+"`."])
    (args.output / "platform-cases.md").write_text("\n".join(lines)+"\n")
    print(json.dumps(summary))
    return int(summary["enabled_pass"] != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
