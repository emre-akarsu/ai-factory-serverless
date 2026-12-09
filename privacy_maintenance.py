"""Preview or apply existing expiry deadlines for one tenant and app on local SQLite."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time


def sweep(db_path, tenant, app, *, apply=False, clock=time.time):
    """Remove expired entries and invalidate caches derived from expired documents.

    A read-only invocation previews matching row counts. A write invocation takes one
    transaction so concurrent changes cannot interleave planning and application.
    """
    if not all(isinstance(s, str) and 0 < len(s.strip()) <= 160 for s in (tenant, app)):
        raise ValueError("Supply tenant and application identifiers of 1 to 160 characters")
    cutoff = clock()
    if not math.isfinite(cutoff):
        raise ValueError("Expected a finite wall-clock time")
    path = Path(db_path).resolve(strict=True)
    mode = "rw" if apply else "ro"
    params = {"tenant": tenant, "app": app, "cutoff": cutoff}
    scope = "tenant=:tenant AND app=:app"
    expired = scope + " AND expires <= :cutoff"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=15)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"memory", "claims", "audit_log", "cache"} <= tables:
            raise ValueError("Expected an initialized factory app database")
        library = {"library_documents", "library_edges"}
        if tables & library and not library <= tables:
            raise ValueError("Incomplete library schema")
        predicates = {"cache": expired}
        if library <= tables:
            # Each document revision contributes to the whole subject's retrieval cache key.
            # Invalidate every cached reply for that subject, as Library.snapshot does on expiry.
            predicates["cache"] = (
                f"{scope} AND (expires <= :cutoff OR subject IN "
                f"(SELECT subject FROM library_documents WHERE {expired}))"
            )
            predicates["library_edges"] = (
                f"{scope} AND EXISTS (SELECT 1 FROM library_documents d WHERE d.tenant=:tenant "
                "AND d.app=:app AND d.subject=library_edges.subject AND d.expires <= :cutoff "
                "AND d.slug IN (library_edges.src, library_edges.dst))"
            )
            predicates["library_documents"] = expired
        counts = {table: db.execute(f"SELECT count(*) FROM {table} WHERE {predicate}", params).fetchone()[0]
                  for table, predicate in predicates.items()}
        if apply:
            # Dependent cache and edge predicates must see the expired documents until the last delete.
            for table, predicate in predicates.items():
                deleted = db.execute(f"DELETE FROM {table} WHERE {predicate}", params).rowcount
                if deleted != counts[table]:
                    raise RuntimeError("Retention operation did not match its transaction plan")
    return {"mode": "applied" if apply else "preview", "cutoff_unix_seconds": cutoff, "matched_rows": counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--apply", action="store_true", help="commit the eligible deletions")
    args = parser.parse_args()
    print(json.dumps(sweep(args.db, args.tenant, args.app, apply=args.apply), indent=2))


if __name__ == "__main__":
    main()
