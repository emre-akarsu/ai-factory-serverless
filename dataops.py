"""Offline data operations for the demo. Work against a quiesced SQLite deployment.

migrate DB applies checksummed, additive DDL. Rolling back to the previous app
binary leaves expanded tables in place. sync DB TENANT APP USER STREAM batch.json
reads ordered local upsert/delete events. export DB DEST emits a sensitive full
instance copy (both stores). import SOURCE NEW_DIRECTORY TRUSTED_SHA256 restores
into NEW_DIRECTORY/factory.sqlite. Transfer the expected digest separately.
"""

import argparse
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unicodedata

from connector_worker import _SCHEMA as CONNECTORS
from factory.control import Control
from factory.governance import Governance
from factory.learning import _CREATE as CANDIDATES
from factory.library import Library, _MAX_DOCS, _RETENTION
from factory.store import Store, _scope


MIGRATIONS = (
    ("CREATE TABLE dataops_streams (tenant TEXT NOT NULL, app TEXT NOT NULL, subject TEXT NOT NULL, "
     "stream TEXT NOT NULL, cursor INTEGER NOT NULL, PRIMARY KEY(tenant,app,subject,stream)) WITHOUT ROWID",
     "CREATE TRIGGER dataops_forget_stream AFTER DELETE ON claims WHEN "
     "substr(OLD.key,1,15)='dataops.stream.' BEGIN DELETE FROM dataops_streams WHERE "
     "tenant=OLD.tenant AND app=OLD.app AND subject=OLD.subject AND stream=substr(OLD.key,16); END"),
    ("ALTER TABLE dataops_streams ADD COLUMN last_event_hash TEXT NOT NULL DEFAULT ''",
     "CREATE INDEX dataops_document_expiry ON library_documents(tenant,app,subject,expires)"),
)
_APP = {"memory", "claims", "cache", "audit_log", "library_documents", "library_edges",
        "factory_crm", "factory_objects", "factory_proposals", "factory_jobs", "factory_receipts",
        "dataops_streams", "connector_grants", "connector_events"}
_GOV = {"quota", "tombstones", "snapshots", "evaluations", "active_stack", "changes", "ticket_candidates"}
_SCOPE = "tenant=? AND app=? AND subject=?"
_LIMIT = 16 << 20
_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def governance_path(db):
    return Path(str(db) + ".governance.sqlite")


def initialize(db):
    """Create tables understood by the current release, including optional entities."""
    store = Store(db)
    Control(store)
    library = Library(store)
    with store._transaction() as conn:
        conn.executescript(CONNECTORS)
    ledger = governance_path(db)
    Governance(ledger)
    with closing(sqlite3.connect(ledger)) as conn, conn:
        conn.execute(CANDIDATES)
    return store, library


def migrate(store, target=None):
    if target is None:
        target = len(MIGRATIONS)
    if type(target) is not int or not 0 <= target <= len(MIGRATIONS):
        raise ValueError("unsupported migration target")
    with store._transaction() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS dataops_history (version INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
        history = conn.execute("SELECT version,digest FROM dataops_history ORDER BY version").fetchall()
        if len(history) > len(MIGRATIONS):
            raise ValueError("database is newer than this build")
        for index, previous in enumerate(history):
            if previous != (index + 1, digest(canonical(MIGRATIONS[index]))):
                raise ValueError("database migration history differs from this build")
        if len(history) > target:
            raise ValueError("destructive down migrations are unsupported; roll back the app binary")
        for index in range(len(history), target):
            statements = MIGRATIONS[index]
            for statement in statements:
                conn.execute(statement)
            conn.execute("INSERT INTO dataops_history(version,digest) VALUES(?,?)", (index+1,digest(canonical(statements))))
    return target


def document_slug(stream, source_id):
    # Identifiers never become SQL, paths, user-visible upstream names, or commands.
    return "ing-" + digest(canonical([stream, source_id]))[:32]


def sync(db, tenant, app, user, stream, events):
    scope = _scope(tenant, app, user)
    if not isinstance(stream, str) or not _NAME.fullmatch(stream):
        raise ValueError("invalid stream")
    if not isinstance(events, list) or len(events) > 256 or len(canonical(events)) > 1 << 20:
        raise ValueError("expected up to 256 events and 1 MiB per batch")
    store, library = initialize(db)
    migrate(store)
    rows = []
    for event in events:
        if not isinstance(event, dict) or event.get("op") not in ("upsert", "delete"):
            raise ValueError("invalid event operation")
        keys = {"seq","op","id"} | ({"text"} if event["op"] == "upsert" else set())
        seq = event.get("seq")
        if set(event) != keys or type(seq) is not int or not 1 <= seq <= 2**63-1:
            raise ValueError("invalid event sequence or fields")
        if not isinstance(event["id"], str) or not 1 <= len(event["id"]) <= 256:
            raise ValueError("invalid source ID")
        if rows and seq != rows[-1][0]+1:
            raise ValueError("events within each batch must be contiguous and ordered")
        body = event.get("text")
        if body is not None and (not isinstance(body,str) or not 1 <= len(body.strip()) <= 2048 or
            any(unicodedata.category(c) in {"Cc","Cf"} and c not in "\n\r\t" for c in body)):
            raise ValueError("invalid document text")
        if event["op"] == "upsert" and body is None:
            raise ValueError("expected document text")
        rows.append((seq, event["op"], document_slug(stream,event["id"]), body, digest(canonical(event))))

    prefix = (*scope, stream)
    with store._transaction() as conn:
        conn.execute("ATTACH DATABASE ? AS gov", (str(governance_path(db)),))
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(f"SELECT 1 FROM gov.tombstones WHERE {_SCOPE}", scope).fetchone():
            raise ValueError("cannot synchronize a retired subject")
        row = conn.execute(f"SELECT cursor,last_event_hash FROM dataops_streams WHERE {_SCOPE} AND stream=?",
                           prefix).fetchone()
        cursor, last = row or (0, "")
        applied = 0
        library._purge(conn, scope)
        for seq, op, slug, body, fingerprint in rows:
            if seq <= cursor:
                if seq == cursor and last and last != fingerprint:
                    raise ValueError("replayed cursor carries a changed event")
                continue
            if seq != cursor + 1:
                raise ValueError("incremental stream has a gap")
            key = (*scope, slug)
            existing = conn.execute(f"SELECT version FROM library_documents WHERE {_SCOPE} AND slug=?", key).fetchone()
            if existing and not existing[0].startswith("sync:"):
                raise ValueError("local edit conflicts with source ownership")
            if op == "upsert":
                count = conn.execute(f"SELECT count(*) FROM library_documents WHERE {_SCOPE}", scope).fetchone()[0]
                if not existing and count >= _MAX_DOCS:
                    raise ValueError("private library capacity reached")
                conn.execute("INSERT INTO library_documents(tenant,app,subject,slug,body,expires,version) "
                             "VALUES(?,?,?,?,?,?,?) ON CONFLICT(tenant,app,subject,slug) DO UPDATE SET "
                             "body=excluded.body,expires=excluded.expires,version=excluded.version",
                             (*key,body.strip(),library.clock()+_RETENTION,"sync:"+fingerprint))
            else:
                library._delete(conn, scope, slug)
            cursor, last, applied = seq, fingerprint, applied+1
        if applied:
            library._clear_cache(conn, scope)
            conn.execute("INSERT OR IGNORE INTO claims(tenant,app,subject,key) VALUES(?,?,?,?)",
                         (*scope,"dataops.stream."+stream))
            conn.execute("INSERT INTO dataops_streams(tenant,app,subject,stream,cursor,last_event_hash) "
                         "VALUES(?,?,?,?,?,?) ON CONFLICT(tenant,app,subject,stream) DO UPDATE SET "
                         "cursor=excluded.cursor,last_event_hash=excluded.last_event_hash", (*prefix,cursor,last))
        return {"cursor":cursor,"applied":applied}


def _tables(conn, schema):
    return {r[0] for r in conn.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type='table' "
                                         "AND name NOT LIKE 'sqlite_%'")}


def _columns(conn, schema, name):
    return [r[1] for r in conn.execute(f'PRAGMA {schema}.table_info("{name}")')]


def _encode_cell(value):
    return {"base64":base64.b64encode(value).decode("ascii")} if isinstance(value,bytes) else value


def _decode_cell(value):
    if isinstance(value, dict) and set(value) == {"base64"}:
        return base64.b64decode(value["base64"], validate=True)
    if value is None or type(value) in (str,float,int):
        return value
    raise ValueError("invalid portable cell value")


def export(db, dest):
    """Write a deterministic logical backup of the whole instance to a fresh file."""
    db, dest = Path(db), Path(dest)
    if not db.is_file() or not governance_path(db).is_file():
        raise ValueError("expected initialized app and governance databases")
    store, _ = initialize(db)
    migrate(store)
    result = {"format":"factory-portable-v1","schema_version":len(MIGRATIONS),"tables":{}}
    with store._transaction() as conn:
        conn.execute("ATTACH DATABASE ? AS gov", (str(governance_path(db)),))
        conn.execute("BEGIN IMMEDIATE")
        # Respect a durable erase intent even if the app crashed before cleanup.
        size = 0
        for schema, expected in (("main",_APP),("gov",_GOV)):
            actual = _tables(conn,schema) - ({"dataops_history"} if schema == "main" else set())
            if actual != expected:
                raise ValueError("unrecognized schema; refusing an incomplete export")
            for name in sorted(expected):
                cols = _columns(conn,schema,name)
                rows = []
                query = f'SELECT x.* FROM {schema}."{name}" x'
                if set(("tenant","app","subject")).issubset(cols) and (schema,name) != ("gov","tombstones"):
                    query += (" WHERE NOT EXISTS (SELECT 1 FROM gov.tombstones erased "
                              "WHERE erased.tenant=x.tenant AND erased.app=x.app AND erased.subject=x.subject)")
                for row in conn.execute(query):
                    record = [_encode_cell(value) for value in row]
                    size += len(canonical(record)) + 1
                    if size > _LIMIT:
                        raise ValueError("portable archive exceeds the 16 MiB pilot limit")
                    rows.append(record)
                result["tables"][schema+"."+name] = {"columns":cols,"rows":sorted(rows,key=canonical)}
    payload = canonical(result)
    if len(payload) > _LIMIT:
        raise ValueError("portable archive exceeds the 16 MiB pilot limit")
    # Publish a completed file using an exclusive link, without clobbering anything.
    with tempfile.NamedTemporaryFile(dir=dest.parent) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, dest)
    return digest(payload)


def restore(source, dest, trusted_sha256):
    source, dest = Path(source), Path(dest)
    if dest.exists():
        raise FileExistsError(dest)
    with source.open("rb") as stream:
        raw = stream.read(_LIMIT+1)
    if len(raw) > _LIMIT or digest(raw) != trusted_sha256:
        raise ValueError("untrusted or oversized archive")
    data = json.loads(raw)
    if (set(data) != {"format","schema_version","tables"} or data["format"] != "factory-portable-v1"
        or data["schema_version"] != len(MIGRATIONS)):
        raise ValueError("unsupported export version")
    expected = {s+"."+t for s,tables in (("main",_APP),("gov",_GOV)) for t in tables}
    if set(data["tables"]) != expected:
        raise ValueError("incomplete or unexpected table set")
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        stage = Path(scratch) / "payload"
        stage.mkdir(mode=0o700)
        db = stage/"factory.sqlite"
        store, _ = initialize(db)
        migrate(store)
        with store._transaction() as conn:
            conn.execute("ATTACH DATABASE ? AS gov", (str(governance_path(db)),))
            conn.execute("BEGIN IMMEDIATE")
            for entry in sorted(expected):
                schema,name = entry.split(".")
                table = data["tables"][entry]
                cols = _columns(conn,schema,name)
                if set(table) != {"columns","rows"} or table["columns"] != cols:
                    raise ValueError("unrecognized columns in export")
                placeholders = ",".join("?" * len(cols))
                conn.executemany(f"INSERT INTO {entry} VALUES ({placeholders})",
                                 ([ _decode_cell(v) for v in row ] for row in table["rows"]))
            # A crash between journaling an erasure and cleanup may leave pre-erasure rows.
            retired = conn.execute("SELECT tenant,app,subject FROM gov.tombstones").fetchall()
        for scope in retired:
            store.forget(*scope)
        os.rename(stage, dest)
    return dest/"factory.sqlite"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="op",required=True)
    subs.add_parser("migrate").add_argument("db")
    cmd = subs.add_parser("sync")
    for name in ("db","tenant","app","user","stream","batch"):
        cmd.add_argument(name)
    cmd = subs.add_parser("export")
    cmd.add_argument("db")
    cmd.add_argument("destination")
    cmd = subs.add_parser("import")
    for name in ("source","destination","sha256"):
        cmd.add_argument(name)
    args = parser.parse_args(argv)
    if args.op == "migrate":
        store,_ = initialize(args.db)
        print(migrate(store))
    elif args.op == "sync":
        with open(args.batch,"rb") as stream:
            raw = stream.read((1<<20)+1)
        if len(raw)>1<<20:
            parser.error("batch exceeds 1 MiB")
        print(json.dumps(sync(args.db,args.tenant,args.app,args.user,args.stream,json.loads(raw))))
    elif args.op == "export":
        print(export(args.db,args.destination))
    else:
        print(restore(args.source,args.destination,args.sha256))


if __name__ == "__main__":
    main()
