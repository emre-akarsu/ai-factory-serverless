"""Local operator controls for authenticated principals and synthetic pilot workspaces.

The caller supplies a Principal from its authentication boundary. The ledger resolves
workspace membership independently on every privileged operation. The bootstrap and
manifest signer are trusted operator interfaces. All data and keys stay local.
"""
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
import hmac
import json
import os
import secrets
import sqlite3


_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace(
 tenant TEXT, app TEXT, owner TEXT NOT NULL, epoch INTEGER NOT NULL,
 PRIMARY KEY(tenant,app));
CREATE TABLE IF NOT EXISTS member(
 tenant TEXT, app TEXT, actor TEXT, enabled INTEGER NOT NULL,
 PRIMARY KEY(tenant,app,actor));
CREATE TABLE IF NOT EXISTS closure(
 tenant TEXT, app TEXT, actor TEXT, PRIMARY KEY(tenant,app,actor));
CREATE TABLE IF NOT EXISTS delegation(
 token_hash TEXT PRIMARY KEY, tenant TEXT, app TEXT, subject TEXT,
 audience TEXT, action TEXT, resource TEXT, expires INTEGER, epoch INTEGER);
CREATE TABLE IF NOT EXISTS asset(
 tenant TEXT, app TEXT, name TEXT, responder TEXT, impact INTEGER,
 PRIMARY KEY(tenant,app,name));
CREATE TABLE IF NOT EXISTS incident(
 tenant TEXT, app TEXT, case_id TEXT, asset TEXT, responder TEXT, priority TEXT,
 status TEXT, outcome TEXT, PRIMARY KEY(tenant,app,case_id));
CREATE TABLE IF NOT EXISTS appeal(
 tenant TEXT, app TEXT, ticket TEXT, subject TEXT, disputed TEXT, remedy TEXT,
 status TEXT, receipt TEXT, PRIMARY KEY(tenant,app,ticket));
CREATE TABLE IF NOT EXISTS usage(
 tenant TEXT, app TEXT, run_id TEXT, parent TEXT, stage TEXT,
 units INTEGER, rate INTEGER, PRIMARY KEY(tenant,app,run_id));
"""


def _text(value, limit=240):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("invalid identifier or text")
    return value


def _integer(value, minimum=0, maximum=1_000_000_000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("integer outside permitted range")
    return value


def _scope(actor):
    return _text(actor.tenant), _text(actor.app)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class AssuranceBook:
    """Single-host operator ledger; methods sharing a scope commit atomically."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        with self._transaction() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def bootstrap(self, tenant, app, owner):
        with self._transaction() as db:
            scope = (_text(tenant), _text(app))
            db.execute("INSERT INTO workspace VALUES(?,?,?,1)", (*scope, _text(owner)))
            db.execute("INSERT INTO member VALUES(?,?,?,1)", (*scope, owner))

    @staticmethod
    def _membership(db, actor, require_owner=False):
        scope = _scope(actor)
        row = db.execute(
            "SELECT w.owner,w.epoch FROM workspace w JOIN member m USING(tenant,app) "
            "WHERE w.tenant=? AND w.app=? AND m.actor=? AND m.enabled=1",
            (*scope, _text(actor.user))).fetchone()
        if not row or (require_owner and (row[0] != actor.user or actor.role != "operator")):
            raise PermissionError("principal lacks workspace authority")
        return row

    def enroll(self, owner, member):
        with self._transaction() as db:
            self._membership(db, owner, True)
            if db.execute("SELECT 1 FROM closure WHERE tenant=? AND app=? AND actor=?",
                          (*_scope(owner), _text(member))).fetchone():
                raise ValueError("identity was permanently retired")
            db.execute("INSERT INTO member VALUES(?,?,?,1) ON CONFLICT(tenant,app,actor) "
                       "DO UPDATE SET enabled=1", (*_scope(owner), _text(member)))

    def owner(self, actor):
        with self._transaction() as db:
            return self._membership(db, actor)[0]

    def transfer(self, actor, successor, expected_epoch):
        with self._transaction() as db:
            old, epoch = self._membership(db, actor, True)
            scope = _scope(actor)
            member = db.execute("SELECT enabled FROM member WHERE tenant=? AND app=? AND actor=?",
                                (*scope, _text(successor))).fetchone()
            if member != (1,) or old == successor or epoch != _integer(expected_epoch, 1):
                raise ValueError("inactive successor or stale transfer")
            db.execute("UPDATE workspace SET owner=?,epoch=epoch+1 WHERE tenant=? AND app=?",
                       (successor, *scope))
            return epoch + 1

    def offboard(self, owner, actor_id):
        with self._transaction() as db:
            self._membership(db, owner, True)
            if owner.user == actor_id:
                raise ValueError("transfer ownership before offboarding the owner")
            scope = _scope(owner)
            changed = db.execute("UPDATE member SET enabled=0 WHERE tenant=? AND app=? AND actor=? AND enabled=1",
                                 (*scope, _text(actor_id))).rowcount
            db.execute("DELETE FROM delegation WHERE tenant=? AND app=? AND subject=?", (*scope, actor_id))
            return bool(changed)

    def retire(self, owner, subject, governance, store):
        """Retire the identity in both local ledgers. Repeat after an interrupted cleanup.

        Trusted operator use requires quiescing writers in the application database.
        Minimal closure and erasure tombstones retain subject keys for replay.
        """
        scope = _scope(owner)
        with self._transaction() as db:
            self._membership(db, owner, True)
            if owner.user == subject:
                raise ValueError("transfer ownership before retirement")
            if not db.execute("SELECT 1 FROM member WHERE tenant=? AND app=? AND actor=?",
                              (*scope, _text(subject))).fetchone():
                raise ValueError("unknown subject")
            db.execute("INSERT OR IGNORE INTO closure VALUES(?,?,?)", (*scope, subject))
            db.execute("UPDATE member SET enabled=0 WHERE tenant=? AND app=? AND actor=?", (*scope, subject))
            db.execute("DELETE FROM appeal WHERE tenant=? AND app=? AND subject=?", (*scope, subject))
            db.execute("DELETE FROM delegation WHERE tenant=? AND app=? AND subject=?", (*scope, subject))
            db.execute("UPDATE asset SET responder=? WHERE tenant=? AND app=? AND responder=?",
                       (owner.user, *scope, subject))
            db.execute("UPDATE incident SET responder=? WHERE tenant=? AND app=? AND responder=?",
                       (owner.user, *scope, subject))
        governance.erase_subject(store, *scope, subject)

    def delegate(self, owner, subject, audience, action, resource, ttl, now):
        with self._transaction() as db:
            _, epoch = self._membership(db, owner, True)
            scope = _scope(owner)
            if (1,) != db.execute("SELECT enabled FROM member WHERE tenant=? AND app=? AND actor=?",
                                  (*scope, _text(subject))).fetchone():
                raise PermissionError("recipient is inactive")
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO delegation VALUES(?,?,?,?,?,?,?,?,?)",
                       (sha256(token.encode()).hexdigest(), *scope, subject, _text(audience), _text(action),
                        _text(resource), _integer(now, 0, 2**53 - 1) + _integer(ttl, 1, 3600), epoch))
            return token

    def authorized(self, actor, token, audience, action, resource, now):
        with self._transaction() as db:
            try:
                _, epoch = self._membership(db, actor)
            except PermissionError:
                return False
            return bool(db.execute(
                "SELECT 1 FROM delegation WHERE token_hash=? AND tenant=? AND app=? AND subject=? "
                "AND audience=? AND action=? AND resource=? AND expires>? AND epoch=?",
                (sha256(_text(token).encode()).hexdigest(), *_scope(actor), actor.user, audience, action,
                 resource, _integer(now, 0, 2**53 - 1), epoch)).fetchone())

    def register_asset(self, owner, name, responder, impact):
        with self._transaction() as db:
            self._membership(db, owner, True)
            scope = _scope(owner)
            if (1,) != db.execute("SELECT enabled FROM member WHERE tenant=? AND app=? AND actor=?",
                                  (*scope, responder)).fetchone():
                raise ValueError("unknown responder")
            db.execute("INSERT INTO asset VALUES(?,?,?,?,?)",
                       (*scope, _text(name), responder, _integer(impact, 1, 5)))

    def incident(self, owner, case_id, asset, likelihood):
        with self._transaction() as db:
            self._membership(db, owner, True)
            scope = _scope(owner)
            row = db.execute("SELECT responder,impact FROM asset WHERE tenant=? AND app=? AND name=?",
                             (*scope, asset)).fetchone()
            if not row:
                raise ValueError("asset is missing from inventory")
            priority = "page" if _integer(likelihood, 1, 5) * row[1] >= 15 else "review"
            db.execute("INSERT INTO incident VALUES(?,?,?,?,?,?,?,?)",
                       (*scope, _text(case_id), asset, row[0], priority, "open", None))
            return {"priority": priority, "assignee": row[0]}

    def resolve_incident(self, actor, case_id, outcome):
        with self._transaction() as db:
            self._membership(db, actor)
            changed = db.execute("UPDATE incident SET status='resolved',outcome=? WHERE tenant=? AND app=? "
                                 "AND case_id=? AND responder=? AND status='open'",
                                 (_text(outcome), *_scope(actor), case_id, actor.user)).rowcount
            return bool(changed)

    def meter(self, owner, run_id, parent, stage, units, micro_usd_per_unit):
        """Record integer micro-USD, once per workspace-scoped event ID."""
        with self._transaction() as db:
            self._membership(db, owner, True)
            scope = _scope(owner)
            if stage not in ("retrieve", "decide", "respond"):
                raise ValueError("unknown stage")
            record = (parent, stage, _integer(units), _integer(micro_usd_per_unit))
            if parent is not None and not db.execute("SELECT 1 FROM usage WHERE tenant=? AND app=? AND run_id=?",
                                                     (*scope, parent)).fetchone():
                raise ValueError("missing parent trace")
            prev = db.execute("SELECT parent,stage,units,rate FROM usage WHERE tenant=? AND app=? AND run_id=?",
                              (*scope, _text(run_id))).fetchone()
            if prev is not None and prev != record:
                raise ValueError("conflicting event replay")
            if prev is None:
                db.execute("INSERT INTO usage VALUES(?,?,?,?,?,?,?)", (*scope, run_id, *record))
            return record[2] * record[3]

    def total(self, owner):
        with self._transaction() as db:
            self._membership(db, owner, True)
            # Sum as Python integers so a portfolio rollup cannot overflow SQLite's signed SUM.
            return sum(u * r for u, r in db.execute("SELECT units,rate FROM usage WHERE tenant=? AND app=?",
                                                    _scope(owner)))

    def appeal(self, actor, ticket, disputed):
        with self._transaction() as db:
            self._membership(db, actor)
            db.execute("INSERT INTO appeal VALUES(?,?,?,?,?,NULL,'open',NULL)",
                       (*_scope(actor), _text(ticket), actor.user, _text(disputed)))
            return "open"

    def correct(self, owner, ticket, remedy):
        with self._transaction() as db:
            self._membership(db, owner, True)
            scope = _scope(owner)
            record = db.execute("SELECT subject,disputed,status,remedy,receipt FROM appeal "
                                "WHERE tenant=? AND app=? AND ticket=?", (*scope, ticket)).fetchone()
            if not record:
                raise KeyError("appeal unavailable")
            if record[0] == owner.user:
                raise PermissionError("appeal requires independent review")
            remedy = _text(remedy)
            if record[2] == "resolved":
                if record[3] != remedy:
                    raise ValueError("receipt already sealed")
                return record[4]
            receipt = sha256(_canonical([*scope, ticket, record[0], record[1], owner.user, remedy])).hexdigest()
            db.execute("UPDATE appeal SET remedy=?,status='resolved',receipt=? WHERE tenant=? AND app=? AND ticket=?",
                       (remedy, receipt, *scope, ticket))
            return receipt

    def view(self, actor, ticket):
        """Render an allowlisted response from a scoped ledger row, independent of requested fields."""
        with self._transaction() as db:
            owner, _ = self._membership(db, actor)
            row = db.execute("SELECT subject,status,remedy,receipt,disputed FROM appeal "
                             "WHERE tenant=? AND app=? AND ticket=?", (*_scope(actor), ticket)).fetchone()
            manager = owner == actor.user and actor.role == "operator"
            if not row or not (manager or row[0] == actor.user):
                raise KeyError("appeal unavailable")
            result = dict(ticket=ticket, status=row[1], resolution=row[2], receipt=row[3])
            if manager:
                result.update(subject=row[0], disputed=row[4])
            return result


def sign_release(key, tenant, artifacts):
    """Bind explicitly supplied artifact bytes to a tenant and a versioned HMAC manifest."""
    if not isinstance(key, bytes) or len(key) < 32 or not artifacts:
        raise ValueError("a signing key of at least 32 bytes and artifacts are required")
    manifest = {"schema": 1, "tenant": _text(tenant),
                "sha256": {_text(name): sha256(data).hexdigest() for name, data in artifacts.items()}}
    return hmac.new(key, _canonical(manifest), sha256).hexdigest()


def verify_release(key, tenant, artifacts, signature):
    return hmac.compare_digest(sign_release(key, tenant, artifacts), signature)
