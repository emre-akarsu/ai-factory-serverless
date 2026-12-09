"""Scoped approvals, transactional outbox, local CRM projection and receipt objects.

All changes reside in one SQLite transaction boundary. A remote CRM would require
its own idempotency key and reconciliation protocol. Calls must receive the
authenticated scope from the application, never from prompt text.
"""

from hashlib import sha256
import json
import re
import time

from .store import _scope


_SCHEMA = """
CREATE TABLE IF NOT EXISTS factory_proposals (
 tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
 digest TEXT NOT NULL, account TEXT NOT NULL, stage TEXT NOT NULL,
 base_version INTEGER NOT NULL, created REAL NOT NULL,
 PRIMARY KEY (tenant, app, subject, digest)
);
CREATE TABLE IF NOT EXISTS factory_jobs (
 seq INTEGER PRIMARY KEY, tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
 digest TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('queued','done','stale')),
 UNIQUE (tenant, app, subject, digest)
);
CREATE INDEX IF NOT EXISTS factory_pending ON factory_jobs(tenant, app, subject, status, seq);
CREATE TABLE IF NOT EXISTS factory_crm (
 tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
 account TEXT NOT NULL, stage TEXT NOT NULL, version INTEGER NOT NULL,
 PRIMARY KEY (tenant, app, subject, account)
);
CREATE TABLE IF NOT EXISTS factory_objects (
 tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
 digest TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY (tenant, app, subject, digest)
);
CREATE TABLE IF NOT EXISTS factory_receipts (
 tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
 proposal TEXT NOT NULL, object_digest TEXT NOT NULL, PRIMARY KEY (tenant, app, subject, proposal)
);
"""
_SCOPE = "tenant=? AND app=? AND subject=?"
_ACCOUNT = r"[a-z][a-z0-9-]{0,31}"
_HASH = r"[a-f0-9]{64}"
_STAGES = ("prospect", "onboarding", "pilot", "active", "closed")
_PROPOSE = re.compile(rf"dry run set crm account ({_ACCOUNT}) stage ({'|'.join(_STAGES)})", re.ASCII | re.I)
_APPROVE = re.compile(rf"approve proposal ({_HASH})", re.ASCII | re.I)
_READ = re.compile(rf"show crm account ({_ACCOUNT})", re.ASCII | re.I)
_RECEIPT = re.compile(rf"show receipt ({_HASH})", re.ASCII | re.I)
_MAX_OBJECT = 64 * 1024


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _fingerprint(scope, account, stage, version):
    return sha256(_encode(["crm.set_stage.v1", *scope, account, stage, version])).hexdigest()


def _store_object(conn, scope, data):
    if not isinstance(data, bytes) or len(data) > _MAX_OBJECT:
        raise ValueError("Object must be bytes up to 65536 bytes")
    digest = sha256(data).hexdigest()
    conn.execute("INSERT OR IGNORE INTO factory_objects VALUES (?,?,?,?,?)", (*scope, digest, data))
    return digest


def _message(operation, ok, answer, **details):
    return {"component": "control", "operation": operation, "ok": ok, "answer": answer, **details}


def forget_scope(conn, tenant, app, user):
    """Remove action records inside the caller's transaction, if initialized."""
    scope = _scope(tenant, app, user)
    present = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'factory_%'"
    )}
    for table in ("factory_receipts", "factory_jobs", "factory_objects", "factory_proposals", "factory_crm"):
        if table in present:
            conn.execute(f"DELETE FROM {table} WHERE {_SCOPE}", scope)


class Control:
    def __init__(self, store):
        self.store = store
        with store._transaction() as conn:
            conn.executescript(_SCHEMA)

    def propose(self, tenant, app, user, account, stage):
        scope = _scope(tenant, app, user)
        if not isinstance(account, str) or not re.fullmatch(_ACCOUNT, account) or stage not in _STAGES:
            raise ValueError("Unsupported CRM account or stage")
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT version FROM factory_crm WHERE {_SCOPE} AND account=?",
                               (*scope, account)).fetchone()
            version = row[0] if row else 0
            digest = _fingerprint(scope, account, stage, version)
            conn.execute("INSERT OR IGNORE INTO factory_proposals VALUES (?,?,?,?,?,?,?,?)",
                         (*scope, digest, account, stage, version, time.time()))
        return _message("dry_run", True, f"Dry run: set CRM account {account} to {stage} "
                        f"from version {version}. Approve proposal {digest}", proposal=digest,
                        account=account, stage=stage, base_version=version)

    def approve(self, tenant, app, user, digest):
        scope = _scope(tenant, app, user)
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT account,stage,base_version FROM factory_proposals "
                               f"WHERE {_SCOPE} AND digest=?", (*scope, digest)).fetchone()
            if row is None or _fingerprint(scope, *row) != digest:
                return _message("approve", False, "No matching proposal for this account.")
            conn.execute("INSERT OR IGNORE INTO factory_jobs(tenant,app,subject,digest,status) "
                         "VALUES (?,?,?,?,'queued')", (*scope, digest))
            status = conn.execute(f"SELECT status FROM factory_jobs WHERE {_SCOPE} AND digest=?",
                                  (*scope, digest)).fetchone()[0]
            return _message("approve", status != "stale", f"Proposal {digest} is {status}.",
                            proposal=digest, status=status)

    def run_next(self, tenant, app, user):
        scope = _scope(tenant, app, user)
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            job = conn.execute(
                f"SELECT seq,digest FROM factory_jobs WHERE {_SCOPE} AND status='queued' "
                "ORDER BY seq LIMIT 1", scope
            ).fetchone()
            if not job:
                return _message("run_job", True, "No approved job is queued.", status="empty")
            seq, digest = job
            account, stage, base_version = conn.execute(
                f"SELECT account,stage,base_version FROM factory_proposals WHERE {_SCOPE} AND digest=?",
                (*scope, digest)
            ).fetchone()
            old = conn.execute(f"SELECT version FROM factory_crm WHERE {_SCOPE} AND account=?",
                               (*scope, account)).fetchone()
            version = old[0] if old else 0
            if _fingerprint(scope, account, stage, base_version) != digest or version != base_version:
                conn.execute("UPDATE factory_jobs SET status='stale' WHERE seq=?", (seq,))
                return _message("run_job", False, "Proposal changed or is stale. Make a new dry run.",
                                proposal=digest, status="stale")
            conn.execute("INSERT INTO factory_crm VALUES (?,?,?,?,?,?) "
                         "ON CONFLICT (tenant,app,subject,account) DO UPDATE SET "
                         "stage=excluded.stage,version=excluded.version", (*scope, account, stage, version+1))
            receipt = {"proposal": digest, "operation": "crm.set_stage.v1", "account": account,
                       "stage": stage, "version": version + 1}
            obj = _store_object(conn, scope, _encode(receipt))
            conn.execute("INSERT INTO factory_receipts VALUES (?,?,?,?,?)", (*scope, digest, obj))
            conn.execute("UPDATE factory_jobs SET status='done' WHERE seq=?", (seq,))
            return _message("run_job", True, f"Set {account} to {stage}. Receipt {digest}.",
                            receipt=receipt, object_digest=obj, status="done")

    def account(self, tenant, app, user, account):
        with self.store._transaction() as conn:
            row = conn.execute(f"SELECT stage,version FROM factory_crm WHERE {_SCOPE} AND account=?",
                               (*_scope(tenant, app, user), account)).fetchone()
            return {"account": account, "stage": row[0], "version": row[1]} if row else None

    def receipt(self, tenant, app, user, digest):
        with self.store._transaction() as conn:
            row = conn.execute("SELECT o.body FROM factory_receipts r JOIN factory_objects o "
                               "USING (tenant,app,subject) WHERE r.tenant=? AND r.app=? AND "
                               "r.subject=? AND r.proposal=? AND o.digest=r.object_digest",
                               (*_scope(tenant, app, user), digest)).fetchone()
            return json.loads(row[0]) if row else None

    def put_object(self, tenant, app, user, data):
        with self.store._transaction() as conn:
            return _store_object(conn, _scope(tenant, app, user), data)

    def get_object(self, tenant, app, user, digest):
        with self.store._transaction() as conn:
            row = conn.execute(f"SELECT body FROM factory_objects WHERE {_SCOPE} AND digest=?",
                               (*_scope(tenant, app, user), digest)).fetchone()
            return row[0] if row else None

    def forget(self, tenant, app, user):
        with self.store._transaction() as conn:
            forget_scope(conn, tenant, app, user)

    def invoke(self, tenant, app, user, prompt):
        if not isinstance(prompt, str) or len(prompt) > 4096:
            return None
        command = " ".join(prompt.split()).lower()
        if match := _PROPOSE.fullmatch(command):
            return self.propose(tenant, app, user, *match.groups())
        if match := _APPROVE.fullmatch(command):
            return self.approve(tenant, app, user, match[1])
        if command == "run next approved job":
            return self.run_next(tenant, app, user)
        if match := _READ.fullmatch(command):
            account = self.account(tenant, app, user, match[1])
            return _message("read_crm", bool(account),
                            f"{match[1]}: {account['stage']} (version {account['version']})."
                            if account else "Account unavailable.", account=account)
        if match := _RECEIPT.fullmatch(command):
            receipt = self.receipt(tenant, app, user, match[1])
            return _message("read_receipt", bool(receipt),
                            _encode(receipt).decode() if receipt else "Receipt unavailable.", receipt=receipt)
        return None
