"""Local administrator console for the single-host appkit SQLite deployment.

The web /v1/forget operation resets a live profile and the subject can continue
using the app. Use retire to permanently disable the scoped identity and replay
its deletion during recovery. Keep the trusted governance ledger independently
protected and recoverable. An unregistered snapshot cannot be restored.

Before retire or restore, stop and drain all runtime and operator writers. Supply
--quiesced only after doing so; the lock probe detects a current writer, but
cannot prevent a stopped service from being restarted. Backup supports live use.
Restore produces a fresh app database and adjacent ledger. Keep the original
deployment offline when switching the app to the recovered pair. For Modal,
stop the deployed app and perform maintenance against the committed data volume
from a single authorized maintenance container. Commit before starting the app.
"""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

from factory.governance import Governance, _publish
from factory.store import Store


def _ledger(db):
    return Path(str(db) + ".governance.sqlite")


def _ro(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def _exists(path):
    if not path.is_file():
        raise ValueError(f"missing file: {path}")
    return path


@contextmanager
def _admin_lock(db):
    # Serializes this operator console. The service uses SQLite transactions.
    fd = os.open(str(db) + ".admin.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another admin command holds the lifecycle lock") from exc
        yield
    finally:
        os.close(fd)


def _check_quiesced(paths, confirmed):
    if not confirmed:
        raise ValueError("stop and drain runtime and operator writers, then supply --quiesced")
    for path in paths:
        if path.exists():
            with closing(sqlite3.connect(path, timeout=0)) as conn:
                try:
                    conn.execute("BEGIN EXCLUSIVE")
                except sqlite3.OperationalError as exc:
                    raise ValueError("database is busy; drain active readers/writers before maintenance") from exc
                finally:
                    conn.rollback()


def _tables(conn, schema="main"):
    return {r[0] for r in conn.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table'")}


def _require_schema(path, names):
    with closing(_ro(_exists(path))) as conn:
        if not set(names).issubset(_tables(conn)):
            raise ValueError("incomplete database schema; recover the original trusted file")


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _counts_with_retired_subjects(conn):
    affected = []
    checked = []
    for table in sorted(_tables(conn)):
        quoted = _quote(table)
        cols = {field[1] for field in conn.execute(f"PRAGMA main.table_info({quoted})")}
        if {"tenant", "app", "subject"}.issubset(cols):
            checked.append(table)
            found = conn.execute(
                f"SELECT 1 FROM main.{quoted} AS data JOIN ledger.tombstones AS tomb "
                "ON data.tenant=tomb.tenant AND data.app=tomb.app AND data.subject=tomb.subject LIMIT 1"
            ).fetchone()
            if found:
                affected.append(table)
    return checked, affected


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def audit(db, snapshot=None, expected_sha256=None):
    """Read-only check; the result exposes table names and counts, never raw rows."""
    _exists(db)
    ledger = _exists(_ledger(db))
    if expected_sha256 and (snapshot is None or not re.fullmatch("[a-fA-F0-9]{64}", expected_sha256)):
        raise ValueError("--expected-sha256 requires --snapshot and a 64-hex-character digest")
    with closing(_ro(db)) as conn:
        conn.execute("ATTACH DATABASE ? AS ledger", (ledger.resolve().as_uri() + "?mode=ro",))
        conn.execute("BEGIN")
        app_ok = conn.execute("PRAGMA main.integrity_check").fetchall() == [("ok",)]
        ledger_ok = conn.execute("PRAGMA ledger.integrity_check").fetchall() == [("ok",)]
        if not {"memory", "cache", "claims", "audit_log"}.issubset(_tables(conn)):
            raise ValueError("application storage schema unavailable")
        if not {"tombstones", "snapshots", "changes"}.issubset(_tables(conn, "ledger")):
            raise ValueError("governance ledger schema unavailable")
        checked, affected = _counts_with_retired_subjects(conn)
        report = {
            "ok": app_ok and ledger_ok and not affected, "app_integrity": app_ok, "ledger_integrity": ledger_ok,
            "subject_tables_checked": checked, "tables_with_retired_rows": affected,
            "registered_snapshots": conn.execute("SELECT count(*) FROM ledger.snapshots").fetchone()[0],
            "retirement_count": conn.execute("SELECT count(*) FROM ledger.tombstones").fetchone()[0],
            "release_change_count": conn.execute("SELECT count(*) FROM ledger.changes").fetchone()[0],
        }
        if snapshot is not None:
            digest = _digest(_exists(snapshot))
            registered = bool(conn.execute("SELECT 1 FROM ledger.snapshots WHERE digest=?", (digest,)).fetchone())
            report.update(snapshot_sha256=digest, snapshot_registered=registered)
            report["ok"] = report["ok"] and registered
            if expected_sha256:
                report["matches_external_digest"] = digest == expected_sha256.lower()
                report["ok"] = report["ok"] and report["matches_external_digest"]
        return report


def restore_pair(db, snapshot, target):
    ledger = _exists(_ledger(db))
    new_ledger = _ledger(target)
    if db.resolve() == target.resolve() or target.exists() or new_ledger.exists():
        raise ValueError("choose a fresh recovery destination for both data and ledger")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".recover-") as tmp:
        data = Path(tmp) / "staged.db"
        staged_ledger = _ledger(data)
        replayed = Governance(ledger).restore(_exists(snapshot), data)
        fd = os.open(staged_ledger, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
        with closing(_ro(ledger)) as src, closing(sqlite3.connect(staged_ledger)) as dst:
            src.backup(dst)
        result = audit(data)
        if not result["ok"]:
            raise ValueError("recovery integrity or retirement audit failed")
        # A crash between publishes leaves only a ledger. A new target is required
        # before retrying. A complete data file is the publication marker.
        _publish(staged_ledger, new_ledger)
        _publish(data, target)
    return {"ok": True, "restored": str(target), "ledger": str(new_ledger), "retirements_replayed": replayed}


def parser():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--db", type=Path, required=True, help="existing app DB or original DB path for recovery")
    sub = cli.add_subparsers(dest="action", required=True)
    audit_cmd = sub.add_parser("audit", help="check both DBs and all scope-bearing tables")
    audit_cmd.add_argument("--snapshot", type=Path)
    audit_cmd.add_argument("--expected-sha256", help="independently preserved trusted snapshot digest")
    backup = sub.add_parser("backup", help="online consistent snapshot, registered in existing ledger")
    backup.add_argument("--to", type=Path, required=True)
    retire = sub.add_parser("retire", help="permanently block and erase a scoped subject")
    for arg in ("tenant", "app", "user"):
        retire.add_argument("--" + arg, required=True)
    restore = sub.add_parser("restore", help="replay retirements and publish a fresh data/ledger pair")
    restore.add_argument("--snapshot", type=Path, required=True)
    restore.add_argument("--to", type=Path, required=True)
    for cmd in (retire, restore):
        cmd.add_argument("--quiesced", action="store_true", help="operator confirms runtime/writers stopped and drained")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    db = args.db
    try:
        if args.action == "audit":
            result = audit(db, args.snapshot, args.expected_sha256)
        else:
            ledger = _exists(_ledger(db))
            if args.action != "restore":
                _exists(db)
            with _admin_lock(db):
                _require_schema(ledger, {"snapshots", "tombstones", "changes", "quota"})
                if args.action != "restore":
                    _require_schema(db, {"memory", "cache", "audit_log", "claims"})
                if args.action == "backup":
                    digest = Governance(ledger).backup(db, args.to)
                    result = {"ok": True, "snapshot": str(args.to), "sha256": digest}
                else:
                    _check_quiesced((db, ledger), args.quiesced)
                    if args.action == "retire":
                        store = Store(db)
                        Governance(ledger).erase_subject(store, args.tenant, args.app, args.user)
                        result = {"ok": True, "retired": True}
                    else:
                        result = restore_pair(db, args.snapshot, args.to)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
