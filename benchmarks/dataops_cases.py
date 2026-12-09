"""Compare data migration, provider exit and connector behaviors on disposable stores."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from unittest.mock import patch

import dataops
from dataops import document_slug, export, governance_path, initialize, migrate, restore, sync
from factory.governance import Governance


SCOPE = ("demo","desk","operator")
OTHER = ("peer","desk","operator")


def _result(name, inputs, expected, enabled, reduced, alternative):
    return {"id":name, "inputs":inputs, "expected":expected, "enabled":enabled,
            "reduced":reduced, "enabled_pass":enabled==expected,
            "reduced_pass":reduced==expected, "reduced_implementation":alternative}


def scenarios(root):
    atomic = []
    for enabled in (True,False):
        db = root / f"migration-{enabled}.sqlite"
        store, _ = initialize(db)
        migrate(store,1)
        statements = ("ALTER TABLE dataops_streams ADD COLUMN partial_expansion INTEGER",
                      "SELECT * FROM deliberately_missing_relation")
        try:
            if enabled:
                with patch.object(dataops,"MIGRATIONS",(dataops.MIGRATIONS[0],statements)):
                    migrate(store)
            else:
                for sql in statements:
                    with store._transaction() as conn:
                        conn.execute(sql)
        except sqlite3.OperationalError:
            pass
        with store._transaction() as conn:
            atomic.append({
                "partially_applied":"partial_expansion" in [r[1] for r in conn.execute("PRAGMA table_info(dataops_streams)")],
                "history":conn.execute("SELECT max(version) FROM dataops_history").fetchone()[0]})
    yield _result("failed-schema-release", ["apply schema v1",*statements,"inspect columns and migration history"],
                  {"partially_applied":False,"history":1}, *atomic, "Each DDL statement autocommits.")

    first = {"seq":1,"op":"upsert","id":"doc-7","text":"Approved fallback is Mercury"}
    deletion = {"seq":2,"op":"delete","id":"doc-7"}
    sync_results = []
    for enabled in (True,False):
        db = root / f"sync-{enabled}.sqlite"
        _,lib = initialize(db)
        def ingest(scope, row):
            if enabled:
                sync(db,*scope,"wiki",[row])
            elif row["op"] == "upsert":
                lib.invoke(*scope,f"Add document fixture: {row['text']}")
        ingest(SCOPE,first)
        before = lib.snapshot(*SCOPE)["documents"][0]["version"]
        ingest(SCOPE,first)
        after = lib.snapshot(*SCOPE)["documents"][0]["version"]
        ingest(OTHER,dict(first,text="Other tenant's supply instructions"))
        ingest(SCOPE,deletion)
        sync_results.append({"replayed_without_new_version":before==after,
                             "remaining_here":len(lib.snapshot(*SCOPE)["documents"]),
                             "remaining_peer":len(lib.snapshot(*OTHER)["documents"])})
    yield _result("incremental-replay-and-deletion",
                  [first,"replay the first event","same source object at peer tenant",deletion],
                  {"replayed_without_new_version":True,"remaining_here":0,"remaining_peer":1},
                  *sync_results, "Add-only importer upserts even a duplicate event and skips delete events.")

    src = root/"production.sqlite"
    store,_=initialize(src)
    store.put_memory(*SCOPE,"region","York")
    store.put_memory(*OTHER,"region","Oslo")
    # Simulate crash between erasure intent and data cleanup.
    with closing(sqlite3.connect(governance_path(src))) as conn,conn:
        conn.execute("INSERT INTO tombstones VALUES(?,?,?)",SCOPE)
    archive = root/"exit.json"
    checksum = export(src,archive)
    packed=restore(archive,root/"new-instance",checksum)
    raw=root/"raw-file.sqlite"
    shutil.copyfile(src,raw)
    results=[]
    peer=[]
    for db in (packed,raw):
        current,_=initialize(db)
        allowed=Governance(governance_path(db)).allow_request(*SCOPE,limit=60,window_seconds=60)
        results.append({"retired_subject_admitted":allowed,"erased_value":current.get_memory(*SCOPE,"region")})
        peer.append(current.get_memory(*OTHER,"region"))
    yield _result("provider-exit-after-interrupted-erasure",
                  ["Remember my region is York","Peer remembers Oslo","Record subject retirement then interrupt cleanup",
                   "Export and import offline","Check retired principal quota and memory"],
                  {"retired_subject_admitted":False,"erased_value":None},*results,
                  "Copy only the application SQLite file and initialize a new governance ledger.")
    yield _result("portable-memory-negative-control",["Read peer subject's region at destination"],
                  "Oslo",*peer,"Copy only the application SQLite file.")


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as td:
        cases=list(scenarios(Path(td)))
    summary={"cases":len(cases),"enabled_pass":sum(c["enabled_pass"] for c in cases),
             "reduced_pass":sum(c["reduced_pass"] for c in cases)}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/"dataops-cases.json").write_text(json.dumps({"summary":summary,"cases":cases},indent=2)+"\n")
    lines=["# Data migration, connector replay and provider exit","",
           f"The complete configuration passed {summary['enabled_pass']}/{len(cases)} local cases. "
           f"The reduced variants passed {summary['reduced_pass']}/{len(cases)}.","",
           "| Case | Full | Reduced |","|---|---|---|"]
    for row in cases:
        lines.append(f"| {row['id']} | {'pass' if row['enabled_pass'] else 'fail'} | "
                     f"{'pass' if row['reduced_pass'] else 'fail'} |")
    for row in cases:
        lines.extend(["","## "+row["id"],"",row["reduced_implementation"],"",
                      *[f"{i}. {p if isinstance(p,str) else json.dumps(p)}" for i,p in enumerate(row["inputs"],1)],
                      "", "Observed with the full implementation — `"+json.dumps(row["enabled"])+"`.",
                      "", "Observed with the reduced implementation — `"+json.dumps(row["reduced"])+"`."])
    lines.extend(["","## Operator commands","",
        "Stop writers before exporting and importing. Use a private directory with sufficient free space. The full-instance archive holds data from every tenant in plaintext and is bounded to 16 MiB. Transfer the trusted SHA-256 separately and encrypt the archive for transport and custody. Hardware, accounts, secret bindings, external backup files, the separately configured monitoring ledger and provider configuration require separate migration. The importer creates a fresh directory and leaves the source available for rollback until cutover.","",
        "```sh","python -m dataops migrate ./factory.sqlite",
        "python -m dataops sync ./factory.sqlite tenant app subject wiki ./batch.json",
        "python -m dataops export ./factory.sqlite ./instance.json",
        'python -m dataops import ./instance.json ./replacement "$TRUSTED_SHA256"',"```","",
        "Run the new app against replacement/factory.sqlite. A code rollback can use the previous binary against the expanded schema. Version history checks reject drift and unsupported down migrations. For sync, provide a JSON array from one trusted local stream, with contiguous positive sequence numbers. Replays through the current cursor skip effects. The current event retains a digest for divergence detection; older historical digests are not retained. A local edit at an upstream-owned key raises a conflict and rolls back the entire batch."])
    (args.output/"dataops-cases.md").write_text("\n".join(lines)+"\n")
    print(json.dumps(summary))
    return int(summary!={"cases":4,"enabled_pass":4,"reduced_pass":1})


if __name__=="__main__":
    raise SystemExit(main())
