"""Single-host quota, release gates and offline recovery for the reference app.

Keep the control database on durable, access-controlled storage outside the
application backup. It contains erasure tombstones and trusted backup digests.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from .store import Store, _scope


_SCHEMA = """
CREATE TABLE IF NOT EXISTS quota (
    tenant TEXT, app TEXT, subject TEXT, window_seconds INTEGER, start INTEGER, used INTEGER,
    PRIMARY KEY(tenant, app, subject)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tombstones (
    tenant TEXT, app TEXT, subject TEXT, PRIMARY KEY(tenant, app, subject)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS snapshots (digest TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS evaluations (
    release TEXT, suite TEXT, scores TEXT NOT NULL, PRIMARY KEY(release, suite)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS active_stack (position INTEGER PRIMARY KEY, release TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY, action TEXT NOT NULL, release TEXT NOT NULL, suite TEXT
);
"""
_METRICS = {"cases", "correct", "unsafe", "work_units"}


def _digest(path):
    with Path(path).open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _check_db(path):
    with closing(sqlite3.connect(path)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"memory", "cache", "claims", "audit_log"}.issubset(tables):
            raise ValueError("application store schema is missing")


@contextmanager
def _staging(target):
    target = Path(target)
    if target.exists():
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=".stage-")
    os.close(fd)
    path = Path(name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _publish(staged, target):
    # Atomic create-only publish on the same POSIX filesystem.
    with staged.open("rb") as stream:
        os.fsync(stream.fileno())
    os.link(staged, target)
    fd = os.open(Path(target).parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _version(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 255:
        raise ValueError("release and suite identifiers must contain 1 to 255 characters")
    return value


class Governance:
    def __init__(self, path, *, track="default"):
        self.track = _version(track)
        self.path = Path(path)
        if os.fspath(path) == ":memory:":
            raise ValueError("governance requires a filesystem path")
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=15)) as conn:
            conn.executescript(_SCHEMA)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                for table in ("active_stack", "changes"):
                    if "track" not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN track TEXT NOT NULL DEFAULT 'default'")

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def allow_request(self, tenant, app, user, *, limit, window_seconds, now=None):
        """Consume one permitted request. Windows are aligned to Unix epoch."""
        scope = _scope(tenant, app, user)
        if type(limit) is not int or limit < 0 or type(window_seconds) is not int or window_seconds < 1:
            raise ValueError("limit must be nonnegative and window_seconds positive integers")
        now = time.time() if now is None else now
        if not math.isfinite(now) or now < 0:
            raise ValueError("invalid clock")
        start = int(now) // window_seconds * window_seconds
        with self._write() as conn:
            if conn.execute(
                "SELECT 1 FROM tombstones WHERE tenant=? AND app=? AND subject=?", scope
            ).fetchone():
                return False
            row = conn.execute(
                "SELECT window_seconds, start, used FROM quota WHERE tenant=? AND app=? AND subject=?", scope
            ).fetchone()
            if row and row[0] == window_seconds and start <= row[1]:
                start, used = row[1], row[2]
            else:
                used = 0
            if used >= limit:
                return False
            conn.execute(
                "INSERT INTO quota VALUES (?,?,?,?,?,?) ON CONFLICT(tenant,app,subject) "
                "DO UPDATE SET window_seconds=excluded.window_seconds,start=excluded.start,used=excluded.used",
                (*scope, window_seconds, start, used + 1)
            )
            return True

    def erase_subject(self, store, tenant, app, user):
        """Journal first, then delete. Retry safely after a crash. Retire the ID."""
        scope = _scope(tenant, app, user)
        with self._write() as conn:
            conn.execute("INSERT OR IGNORE INTO tombstones VALUES (?,?,?)", scope)
            conn.execute("DELETE FROM quota WHERE tenant=? AND app=? AND subject=?", scope)
        store.forget(*scope)

    def backup(self, database, snapshot):
        """Create an online consistent data snapshot and register its SHA-256."""
        database = Path(database)
        if not database.is_file() or database.resolve() == self.path.resolve():
            raise ValueError("expected an existing separate application database")
        with _staging(snapshot) as staged:
            with closing(sqlite3.connect(database, timeout=15)) as src, closing(sqlite3.connect(staged)) as dst:
                src.backup(dst)
            _check_db(staged)
            digest = _digest(staged)
            with self._write() as conn:
                conn.execute("INSERT OR IGNORE INTO snapshots VALUES (?)", (digest,))
            _publish(staged, snapshot)
            return digest

    def restore(self, snapshot, target):
        """Publish a fresh offline database only after integrity and erasure replay.

        Operators quiesce writes/erasure during cutover. All tombstones are
        replayed, including ones logged before a snapshot; retired IDs must stay
        retired. Backup files and the ledger need separate protection/retention.
        """
        with _staging(target) as staged:
            shutil.copyfile(snapshot, staged)
            digest = _digest(staged)
            with self._write() as conn:
                if not conn.execute("SELECT 1 FROM snapshots WHERE digest=?", (digest,)).fetchone():
                    raise ValueError("unregistered or changed backup")
                _check_db(staged)
                db = Store(staged)
                count = 0
                for scope in conn.execute("SELECT tenant, app, subject FROM tombstones"):
                    db.forget(*scope)
                    count += 1
                _check_db(staged)
                _publish(staged, target)
            return count

    def record_evaluation(self, release, suite, scores):
        _version(release)
        _version(suite)
        if not isinstance(scores, dict) or scores.keys() != _METRICS:
            raise ValueError("expected cases, correct, unsafe and work_units")
        if any(type(v) is not int or v < 0 for v in scores.values()) or (
            not scores["cases"] or max(scores["correct"], scores["unsafe"]) > scores["cases"]
        ):
            raise ValueError("invalid evaluation counts")
        encoded = json.dumps(scores, sort_keys=True)
        with self._write() as conn:
            previous = conn.execute(
                "SELECT scores FROM evaluations WHERE release=? AND suite=?", (release, suite)
            ).fetchone()
            if previous and previous[0] != encoded:
                raise ValueError("evaluation already recorded with different scores")
            conn.execute("INSERT OR IGNORE INTO evaluations VALUES (?,?,?)", (release, suite, encoded))

    @staticmethod
    def _scores(conn, release, suite):
        row = conn.execute("SELECT scores FROM evaluations WHERE release=? AND suite=?", (release, suite)).fetchone()
        if not row:
            raise ValueError("missing evaluation on the required suite")
        return json.loads(row[0])

    def _active(self, conn):
        row = conn.execute(
            "SELECT release FROM active_stack WHERE track=? ORDER BY position DESC LIMIT 1", (self.track,)
        ).fetchone()
        return row[0] if row else None

    def active_release(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as conn:
            return self._active(conn)

    def promote(self, release, suite, *, expected):
        """Explicit compare-and-set. expected=None bootstraps a first safe release."""
        _version(release)
        _version(suite)
        with self._write() as conn:
            active = self._active(conn)
            if active != expected:
                raise ValueError("incumbent changed")
            candidate = self._scores(conn, release, suite)
            if candidate["unsafe"]:
                raise ValueError("unsafe cases failed release gate")
            if active is not None:
                old = self._scores(conn, active, suite)
                if candidate["cases"] != old["cases"] or candidate["correct"] < old["correct"] or candidate["work_units"] > old["work_units"]:
                    raise ValueError("coverage, accuracy or work budget failed release gate")
            if active != release:
                conn.execute("INSERT INTO active_stack(release,track) VALUES (?,?)", (release, self.track))
                conn.execute("INSERT INTO changes(action,release,suite,track) VALUES ('promote',?,?,?)", (release,suite,self.track))
            return release

    def rollback(self, *, expected):
        """Return to the preceding promoted release; fail closed on a stale pointer."""
        with self._write() as conn:
            if self._active(conn) != expected:
                raise ValueError("incumbent changed")
            if conn.execute("SELECT count(*) FROM active_stack WHERE track=?", (self.track,)).fetchone()[0] < 2:
                raise ValueError("no preceding release")
            conn.execute("DELETE FROM active_stack WHERE position=(SELECT max(position) FROM active_stack WHERE track=?)", (self.track,))
            active = self._active(conn)
            conn.execute("INSERT INTO changes(action,release,track) VALUES ('rollback',?,?)", (active, self.track))
            return active
