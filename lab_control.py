"""Operator-side local control plane for app registration, releases and reviewed work.

Callers supply an already authenticated (tenant, app) scope and actor. The scope
selects records, not identity. Fulfillment records model prepaid synthetic offers;
this module has no payment provider or network transport.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from dataclasses import fields
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from dataops import canonical
from factory.engine import Features


_SCHEMA = """
CREATE TABLE IF NOT EXISTS apps(
 tenant TEXT, app TEXT, owner TEXT NOT NULL, region TEXT NOT NULL, active TEXT, previous TEXT,
 PRIMARY KEY(tenant,app));
CREATE TABLE IF NOT EXISTS artifacts(
 tenant TEXT, app TEXT, digest TEXT, payload BLOB NOT NULL, signature TEXT NOT NULL, retired INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant,app,digest), FOREIGN KEY(tenant,app) REFERENCES apps(tenant,app));
CREATE TABLE IF NOT EXISTS cases(
 tenant TEXT, app TEXT, case_id TEXT, creator TEXT NOT NULL, reviewer TEXT NOT NULL, expires INTEGER NOT NULL,
 title TEXT NOT NULL, status TEXT NOT NULL, remedy TEXT, PRIMARY KEY(tenant,app,case_id),
 FOREIGN KEY(tenant,app) REFERENCES apps(tenant,app));
CREATE TABLE IF NOT EXISTS offers(
 tenant TEXT, app TEXT, offer TEXT, cents INTEGER NOT NULL, seconds INTEGER NOT NULL,
 PRIMARY KEY(tenant,app,offer), FOREIGN KEY(tenant,app) REFERENCES apps(tenant,app));
CREATE TABLE IF NOT EXISTS orders(
 tenant TEXT, app TEXT, order_id TEXT, buyer TEXT NOT NULL, offer TEXT NOT NULL,
 cents INTEGER NOT NULL, ends INTEGER NOT NULL, refunded INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant,app,order_id), FOREIGN KEY(tenant,app,offer) REFERENCES offers(tenant,app,offer));
"""
_CONFIGURABLE_FEATURES = {feature.name for feature in fields(Features)} - {"guardrails"}
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")


def _identifier(value):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ValueError("invalid identifier")
    return value


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError("invalid record text")
    return value.strip()


class ControlPlane:
    def __init__(self, database, signing_key, *, clock=time.time):
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("a separate catalog signing key of at least 32 bytes is required")
        if str(database) == ":memory:":
            raise ValueError("use a file database for multi-connection transactions")
        self.database = Path(database)
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.database, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        self.key = signing_key
        self.clock = clock
        with self.connection() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def connection(self, *, write=False):
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def _scope(scope):
        if not isinstance(scope, tuple) or len(scope) != 2:
            raise ValueError("provide tenant and application")
        return tuple(_identifier(part) for part in scope)

    @staticmethod
    def _one(db, sql, args):
        row = db.execute(sql, args).fetchone()
        if row is None:
            raise LookupError("scoped record not found")
        return row

    def register(self, scope, owner, region):
        scope = self._scope(scope)
        with self.connection(write=True) as db:
            db.execute("INSERT INTO apps(tenant,app,owner,region) VALUES(?,?,?,?)",
                       (*scope, _identifier(owner), _identifier(region)))

    def registration(self, scope):
        with self.connection() as db:
            return dict(self._one(db, "SELECT owner,region,active,previous FROM apps WHERE tenant=? AND app=?",
                                  self._scope(scope)))

    def publish(self, scope, actor, manifest):
        scope = self._scope(scope)
        if not isinstance(manifest, dict) or set(manifest) != {"version", "features"}:
            raise ValueError("expected version and feature flags")
        _identifier(manifest["version"])
        if not isinstance(manifest["features"], dict) or any(
            k not in _CONFIGURABLE_FEATURES or type(v) is not bool for k, v in manifest["features"].items()
        ):
            raise ValueError("invalid feature flags")
        payload = canonical(manifest)
        digest = hashlib.sha256(payload).hexdigest()
        signature = self._signature(scope, digest, payload)
        with self.connection(write=True) as db:
            self._require_owner(db, scope, actor)
            db.execute("INSERT OR IGNORE INTO artifacts(tenant,app,digest,payload,signature) VALUES(?,?,?,?,?)",
                       (*scope, digest, payload, signature))
        return digest

    def _require_owner(self, db, scope, actor):
        row = self._one(db, "SELECT owner,active,previous FROM apps WHERE tenant=? AND app=?", scope)
        if row["owner"] != _identifier(actor):
            raise PermissionError("application owner required")
        return row

    def _signature(self, scope, digest, body):
        return hmac.digest(self.key, canonical([*scope, digest]) + body, "sha256").hex()

    def _manifest(self, db, scope, digest):
        row = self._one(db, "SELECT * FROM artifacts WHERE tenant=? AND app=? AND digest=?", (*scope, digest))
        if row["retired"]:
            raise ValueError("artifact retired")
        payload = row["payload"]
        if hashlib.sha256(payload).hexdigest() != digest or not hmac.compare_digest(
            self._signature(scope, digest, payload), row["signature"]
        ):
            raise ValueError("artifact verification failed")
        return json.loads(payload)

    def manifest(self, scope, digest):
        with self.connection() as db:
            return self._manifest(db, self._scope(scope), digest)

    def retire(self, scope, actor, digest):
        scope = self._scope(scope)
        with self.connection(write=True) as db:
            app = self._require_owner(db, scope, actor)
            self._manifest(db, scope, digest)
            if digest in (app["active"], app["previous"]):
                raise ValueError("release still in serving or rollback slot")
            db.execute("UPDATE artifacts SET retired=1 WHERE tenant=? AND app=? AND digest=?", (*scope, digest))

    def route(self, scope, actor, digest, *, expected):
        """Atomically compare the active digest before switching an app to a release."""
        scope = self._scope(scope)
        with self.connection(write=True) as db:
            row = self._require_owner(db, scope, actor)
            if row["active"] != expected:
                raise ValueError("stale release pointer")
            manifest = self._manifest(db, scope, digest)
            if digest != expected:
                db.execute("UPDATE apps SET previous=active,active=? WHERE tenant=? AND app=?", (digest, *scope))
            return manifest

    def ask(self, scope, subject, prompt, engine):
        """Apply the registered release snapshot to this single in-process request."""
        scope = self._scope(scope)
        with self.connection() as db:
            db.execute("BEGIN")
            row = self._one(db, "SELECT active FROM apps WHERE tenant=? AND app=?", scope)
            manifest = self._manifest(db, scope, row["active"])
        return engine.ask(prompt, tenant=scope[0], app=scope[1], user=subject,
                          features=Features(**manifest["features"]))

    def create_case(self, scope, case_id, actor, reviewer, title, ttl):
        scope = self._scope(scope)
        actor, reviewer = _identifier(actor), _identifier(reviewer)
        if actor == reviewer or type(ttl) is not int or not 1 <= ttl <= 86400:
            raise ValueError("choose a separate reviewer and bounded expiry")
        with self.connection(write=True) as db:
            db.execute("INSERT INTO cases VALUES(?,?,?,?,?,?,?,'waiting',NULL)",
                       (*scope, _identifier(case_id), actor, reviewer, int(self.clock()) + ttl, _text(title)))

    def case(self, scope, case_id):
        with self.connection() as db:
            return dict(self._one(db, "SELECT title,status,creator,reviewer,remedy,expires FROM cases "
                                  "WHERE tenant=? AND app=? AND case_id=?", (*self._scope(scope), case_id)))

    def advance_case(self, scope, case_id, actor, target, remedy=None):
        key = (*self._scope(scope), _identifier(case_id))
        with self.connection(write=True) as db:
            row = self._one(db, "SELECT * FROM cases WHERE tenant=? AND app=? AND case_id=?", key)
            if row["status"] == "waiting" and target in ("approved", "rejected"):
                if row["reviewer"] != actor:
                    raise PermissionError("assigned reviewer required")
                if int(self.clock()) >= row["expires"]:
                    raise ValueError("handoff expired")
                remedy = _text(remedy)
            elif row["status"] == "approved" and target == "resolved":
                if row["creator"] != actor:
                    raise PermissionError("request owner required")
                if int(self.clock()) >= row["expires"]:
                    raise ValueError("approval expired")
                remedy = row["remedy"]
            else:
                raise ValueError("invalid case transition")
            db.execute("UPDATE cases SET status=?,remedy=? WHERE tenant=? AND app=? AND case_id=?",
                       (target, remedy, *key))
        return target

    def offer(self, scope, actor, offer, cents, seconds):
        scope = self._scope(scope)
        if type(cents) is not int or not 0 < cents <= 10**8 or type(seconds) is not int or not 0 < seconds <= 31536000:
            raise ValueError("invalid price or duration")
        with self.connection(write=True) as db:
            self._require_owner(db, scope, actor)
            db.execute("INSERT INTO offers VALUES(?,?,?,?,?)", (*scope, _identifier(offer), cents, seconds))

    def fulfill(self, scope, order, buyer, offer, paid_cents):
        scope = self._scope(scope)
        order, buyer, offer = map(_identifier, (order, buyer, offer))
        with self.connection(write=True) as db:
            terms = self._one(db, "SELECT cents,seconds FROM offers WHERE tenant=? AND app=? AND offer=?",
                              (*scope, offer))
            if type(paid_cents) is not int or paid_cents != terms["cents"]:
                raise ValueError("payment does not match the simulated offer")
            old = db.execute("SELECT * FROM orders WHERE tenant=? AND app=? AND order_id=?", (*scope, order)).fetchone()
            if old is not None:
                if old["buyer"] != buyer or old["offer"] != offer:
                    raise ValueError("order already binds a different fulfillment")
                return "refunded" if old["refunded"] else "duplicate"
            db.execute("INSERT INTO orders VALUES(?,?,?,?,?,?,?,0)",
                       (*scope, order, buyer, offer, paid_cents, int(self.clock()) + terms["seconds"]))
        return "fulfilled"

    def entitled(self, scope, buyer, offer):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM orders WHERE tenant=? AND app=? AND buyer=? AND offer=? AND "
                              "ends>? AND refunded=0 LIMIT 1",
                              (*self._scope(scope), buyer, offer, int(self.clock()))).fetchone() is not None

    def refund(self, scope, actor, order):
        scope = self._scope(scope)
        with self.connection(write=True) as db:
            self._require_owner(db, scope, actor)
            return bool(db.execute("UPDATE orders SET refunded=1 WHERE tenant=? AND app=? AND order_id=? "
                                   "AND refunded=0", (*scope, order)).rowcount)


def run_team(tasks, execute, *, budget, workers=2):
    """Execute a finite DAG of trusted callables in waves; only independent tasks overlap.

    Budget is a pre-dispatch ceiling on task count. Exceptions stop later waves.
    Tasks are read-only or independently idempotent; running threads are not preempted.
    """
    if not isinstance(tasks, dict) or type(budget) is not int or not 1 <= budget <= 64:
        raise ValueError("invalid task budget")
    if not 1 <= len(tasks) <= budget or type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("team outside execution bounds")
    remaining = {}
    for name, dependencies in tasks.items():
        _identifier(name)
        if not isinstance(dependencies, (list, tuple)) or any(not isinstance(x, str) for x in dependencies):
            raise ValueError("expected named dependencies")
        if not set(dependencies) <= tasks.keys():
            raise ValueError("unknown dependency")
        remaining[name] = set(dependencies)
    waves, planned = [], set()
    while remaining:
        wave = sorted(name for name, deps in remaining.items() if deps <= planned)
        if not wave:
            raise ValueError("cycle in team DAG")
        waves.append(wave)
        planned.update(wave)
        for name in wave:
            del remaining[name]
    results = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for wave in waves:
            pending = {pool.submit(execute, name, {dep: results[dep] for dep in tasks[name]}): name for name in wave}
            for f in as_completed(pending):
                results[pending[f]] = f.result()
    return {name: results[name] for name in tasks}
