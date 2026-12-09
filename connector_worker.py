"""Trusted, local-only scheduler and credential broker for the CRM preview workload."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from factory.control import Control, _ACCOUNT, _STAGES, _fingerprint
from factory.governance import Governance
from factory.store import Store, _scope


AUDIENCE = "local-crm-preview.v1"
REFERENCE = "crm-preview-primary"
ANCHOR = "connector-worker-v1"
_SCOPE = "tenant=? AND app=? AND subject=?"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS connector_grants (
 tenant TEXT, app TEXT, subject TEXT, grant_id TEXT, account TEXT NOT NULL,
 audience TEXT NOT NULL, reference TEXT NOT NULL, expires INTEGER NOT NULL, revoked INTEGER NOT NULL,
 PRIMARY KEY(tenant,app,subject,grant_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS connector_events (
 tenant TEXT, app TEXT, subject TEXT, event TEXT, grant_id TEXT NOT NULL, account TEXT NOT NULL,
 stage TEXT NOT NULL, due INTEGER NOT NULL, status TEXT NOT NULL, proposal TEXT,
 PRIMARY KEY(tenant,app,subject,event)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS connector_due ON connector_events(tenant,app,subject,status,due,event);
CREATE TRIGGER IF NOT EXISTS connector_purge AFTER DELETE ON claims WHEN OLD.key='connector-worker-v1'
BEGIN
 DELETE FROM connector_events WHERE tenant=OLD.tenant AND app=OLD.app AND subject=OLD.subject;
 DELETE FROM connector_grants WHERE tenant=OLD.tenant AND app=OLD.app AND subject=OLD.subject;
END;
"""


def _credential_accepted(reference):
    """Resolve the sole allowed reference in memory. The mock peer pins a digest independently."""
    if reference != REFERENCE:
        return False
    raw = os.environ.get("FACTORY_CRM_PREVIEW_SECRET", "")
    accepted = os.environ.get("FACTORY_CRM_PREVIEW_ACCEPT_SHA256", "")
    if not 32 <= len(raw) <= 512 or not re.fullmatch(r"[a-f0-9]{64}", accepted):
        return False
    actual = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return hmac.compare_digest(actual, accepted)


def _valid_target(account, stage):
    if not isinstance(account, str) or not re.fullmatch(_ACCOUNT, account) or stage not in _STAGES:
        raise ValueError("Unsupported CRM target or stage.")


def _epoch(value):
    if type(value) is not int or not 0 <= value < (1 << 62):
        raise ValueError("Expected a nonnegative UTC epoch in seconds.")
    return value


class Worker:
    def __init__(self, database, scope, *, clock=time.time):
        if not database or str(database) == ":memory:":
            raise ValueError("Use a persistent local SQLite database.")
        self.scope = _scope(*scope)
        self.clock = clock
        self.rights = Path(str(database) + ".governance.sqlite")
        if Path(database).exists() and Path(database).stat().st_size > 0:
            if not self.rights.is_file():
                raise ValueError("Restore the existing governance ledger before running the connector.")
            with closing(sqlite3.connect(self.rights.resolve().as_uri() + "?mode=ro", uri=True)) as check:
                if not check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tombstones'").fetchone():
                    raise ValueError("Restore the existing governance ledger before running the connector.")
        self.store = Store(database)
        Control(self.store)
        Governance(self.rights)
        with self.store._transaction() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _write(self):
        if not self.rights.is_file():
            raise ValueError("Restore the existing governance ledger before running the connector.")
        with self.store._transaction() as conn:
            conn.execute("ATTACH DATABASE ? AS rights", (str(self.rights),))
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM rights.tombstones WHERE " + _SCOPE, self.scope).fetchone():
                raise PermissionError("Subject retired.")
            yield conn

    def grant(self, account, ttl, *, audience=AUDIENCE, reference=REFERENCE):
        _valid_target(account, "pilot")
        if audience != AUDIENCE or reference != REFERENCE:
            raise ValueError("Unsupported audience or credential reference.")
        if type(ttl) is not int or not 1 <= ttl <= 86400:
            raise ValueError("Grant lifetime must be between 1 and 86400 seconds.")
        grant_id = secrets.token_hex(16)
        with self._write() as conn:
            conn.execute("INSERT OR IGNORE INTO claims VALUES (?,?,?,?)", (*self.scope, ANCHOR))
            conn.execute("INSERT INTO connector_grants VALUES (?,?,?,?,?,?,?,?,0)",
                         (*self.scope, grant_id, account, audience, reference, int(self.clock()) + ttl))
        return grant_id

    def revoke(self, grant):
        with self._write() as conn:
            return bool(conn.execute("UPDATE connector_grants SET revoked=1 WHERE " + _SCOPE +
                                     " AND grant_id=?", (*self.scope, grant)).rowcount)

    def enqueue(self, event, grant, account, stage, due):
        """Use the same event ID and absolute due time when the source retries."""
        _valid_target(account, stage)
        if not isinstance(event, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", event):
            raise ValueError("Use an opaque event ID of 1–96 letters, digits, dots, dashes or underscores.")
        due = _epoch(due)
        payload = (grant, account, stage, due)
        with self._write() as conn:
            existing = conn.execute("SELECT grant_id,account,stage,due FROM connector_events WHERE " +
                                    _SCOPE + " AND event=?", (*self.scope, event)).fetchone()
            if existing:
                if existing != payload:
                    raise ValueError("Event ID already binds a different request.")
                return "duplicate"
            allowed = conn.execute("SELECT 1 FROM connector_grants WHERE " + _SCOPE +
                                   " AND grant_id=? AND account=? AND audience=? AND revoked=0 AND expires>?",
                                   (*self.scope, grant, account, AUDIENCE, int(self.clock()))).fetchone()
            if not allowed:
                raise PermissionError("No eligible scoped grant.")
            conn.execute("INSERT INTO connector_events VALUES (?,?,?,?,?,?,?,?,'pending',NULL)",
                         (*self.scope, event, *payload))
        return "queued"

    def drain(self, limit=25):
        """Check authorization and atomically record each preview and its terminal event state."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Drain limit must be 1–100.")
        outcomes = []
        with self._write() as conn:
            now = int(self.clock())
            jobs = conn.execute("SELECT event,grant_id,account,stage FROM connector_events WHERE " +
                                _SCOPE + " AND status='pending' AND due<=? ORDER BY due,event LIMIT ?",
                                (*self.scope, now, limit)).fetchall()
            for event, grant, account, stage in jobs:
                row = conn.execute("SELECT reference FROM connector_grants WHERE " + _SCOPE +
                                   " AND grant_id=? AND account=? AND audience=? AND revoked=0 AND expires>?",
                                   (*self.scope, grant, account, AUDIENCE, int(self.clock()))).fetchone()
                digest = None
                if row is None:
                    status = "denied"
                elif not _credential_accepted(row[0]):
                    outcomes.append({"event": event, "status": "credential_unavailable"})
                    continue
                else:
                    _valid_target(account, stage)
                    crm = conn.execute("SELECT version FROM factory_crm WHERE " + _SCOPE + " AND account=?",
                                       (*self.scope, account)).fetchone()
                    version = crm[0] if crm else 0
                    digest = _fingerprint(self.scope, account, stage, version)
                    conn.execute("INSERT OR IGNORE INTO factory_proposals VALUES (?,?,?,?,?,?,?,?)",
                                 (*self.scope, digest, account, stage, version, self.clock()))
                    status = "previewed"
                conn.execute("UPDATE connector_events SET status=?,proposal=? WHERE " + _SCOPE +
                             " AND event=?", (status, digest, *self.scope, event))
                outcomes.append({"event": event, "status": status, "proposal": digest})
        return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for param in ("db", "tenant", "app", "user"):
        parser.add_argument("--" + param, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant")
    grant.add_argument("--account", required=True)
    grant.add_argument("--ttl", type=int, required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--grant", required=True)
    enqueue = commands.add_parser("enqueue")
    for param in ("event", "grant", "account", "stage"):
        enqueue.add_argument("--" + param, required=True)
    enqueue.add_argument("--due", type=int, required=True, help="UTC epoch seconds, 0 for immediate")
    commands.add_parser("drain").add_argument("--limit", type=int, default=25)
    args = parser.parse_args()
    try:
        worker = Worker(args.db, (args.tenant, args.app, args.user))
        if args.command == "grant":
            result = {"grant": worker.grant(args.account, args.ttl)}
        elif args.command == "revoke":
            result = {"found": worker.revoke(args.grant)}
        elif args.command == "enqueue":
            result = {"status": worker.enqueue(args.event, args.grant, args.account, args.stage, args.due)}
        else:
            result = worker.drain(args.limit)
    except (PermissionError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
