"""Tenant, application and subject scoped storage for a single SQLite host.

The caller obtains scope from an authenticated principal. Each operation owns a
short transaction. Use one filesystem with SQLite locking semantics: separate
serverless container volume mounts are not a shared transactional database.
"""
from contextlib import closing, contextmanager
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from threading import Lock


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory (
    tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
    key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (tenant, app, subject, key)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cache (
    tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
    key TEXT NOT NULL, value TEXT NOT NULL, expires REAL NOT NULL,
    PRIMARY KEY (tenant, app, subject, key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS cache_expiry ON cache(expires);
CREATE TABLE IF NOT EXISTS claims (
    tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL, key TEXT NOT NULL,
    PRIMARY KEY (tenant, app, subject, key)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY, time REAL NOT NULL,
    tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL,
    event TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_scope ON audit_log(tenant, app, subject);
"""
_SCOPE = "tenant = ? AND app = ? AND subject = ?"
_EVENT = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
# Numeric counters and flags avoid persisting raw prompts, responses or tokens.
_AUDIT_METRICS = frozenset({
    "allowed", "blocked", "cache_hit", "duration_ms", "elapsed_ms", "latency_ms",
    "input_tokens", "output_tokens", "retrieved", "steps", "success", "tool_calls",
})


def _ident(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("scope identifiers and keys must contain 1 to 512 characters")
    return value


def _scope(tenant, app, user):
    return _ident(tenant), _ident(app), _ident(user)


def _json(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


class Store:
    def __init__(self, path):
        self._database = os.fspath(path)
        self._lock = Lock()
        self._anchor = None
        if self._database == ":memory:":
            self._anchor = self._connect()
        else:
            db = Path(path)
            db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # SQLite inherits permissions of the database for its journal files.
            fd = os.open(db, os.O_RDWR | os.O_CREAT, 0o600)
            os.close(fd)
        with self._transaction() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self):
        return sqlite3.connect(self._database, timeout=15, check_same_thread=False)

    @contextmanager
    def _transaction(self):
        if self._database == ":memory:":
            with self._lock:
                if self._anchor is None:
                    raise RuntimeError("store is closed")
                with self._anchor:
                    yield self._anchor
        else:
            with closing(self._connect()) as conn, conn:
                yield conn

    def close(self):
        """Release a :memory: store's anchor. On-disk stores hold no open handle."""
        with self._lock:
            if self._anchor is not None:
                self._anchor.close()
                self._anchor = None

    def get_memory(self, tenant, app, user, key):
        params = (*_scope(tenant, app, user), _ident(key))
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT value FROM memory WHERE {_SCOPE} AND key = ?", params
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put_memory(self, tenant, app, user, key, value):
        params = (*_scope(tenant, app, user), _ident(key), _json(value))
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO memory VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (tenant, app, subject, key) DO UPDATE SET value = excluded.value",
                params,
            )

    def get_cache(self, tenant, app, user, key):
        params = (*_scope(tenant, app, user), _ident(key), time.time())
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT value FROM cache WHERE {_SCOPE} AND key = ? AND expires > ?", params
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put_cache(self, tenant, app, user, key, value, ttl):
        """Store a JSON value for ttl seconds; a zero TTL expires immediately."""
        if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl < 0:
            raise ValueError("ttl must be a finite non-negative number of seconds")
        now = time.time()
        params = (*_scope(tenant, app, user), _ident(key), _json(value), now + ttl)
        with self._transaction() as conn:
            conn.execute("DELETE FROM cache WHERE expires <= ?", (now,))
            conn.execute(
                "INSERT INTO cache VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (tenant, app, subject, key) DO UPDATE "
                "SET value = excluded.value, expires = excluded.expires", params
            )

    def audit(self, tenant, app, user, event, details):
        """Record a server-chosen event code and allowlisted numeric metrics only."""
        if not isinstance(event, str) or not _EVENT.fullmatch(event):
            raise ValueError("invalid audit event code")
        if not isinstance(details, dict):
            raise ValueError("audit details must be a dictionary")
        metrics = {}
        for name in _AUDIT_METRICS.intersection(details):
            value = details[name]
            if type(value) in (bool, int, float) and math.isfinite(value):
                metrics[name] = value
        params = (time.time(), *_scope(tenant, app, user), event, _json(metrics))
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO audit_log (time, tenant, app, subject, event, details) "
                "VALUES (?, ?, ?, ?, ?, ?)", params
            )

    def claim(self, tenant, app, user, key):
        """True only for the caller that first records this scoped key.

        The claim survives restarts. External effects require their own transaction
        or replay protocol if a worker crashes after claiming and before completion.
        """
        params = (*_scope(tenant, app, user), _ident(key))
        with self._transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO claims VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING", params
            )
            return cursor.rowcount == 1

    def forget(self, tenant, app, user):
        """Atomically remove this subject's core, control and library records."""
        from .control import forget_scope as forget_control
        from .library import forget_scope as forget_library
        from .rfq import forget_scope as forget_procurement

        params = _scope(tenant, app, user)
        with self._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            forget_control(conn, *params)
            forget_library(conn, *params)
            forget_procurement(conn, *params)
            for table in ("memory", "cache", "claims", "audit_log"):
                conn.execute(f"DELETE FROM {table} WHERE {_SCOPE}", params)
