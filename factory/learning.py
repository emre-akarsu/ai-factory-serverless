"""Trusted offline feedback training for the shared advisory ticket route.

Only run the CLI with curated synthetic examples cleared for every app/tenant.
It never reads tickets, audit events, user memory, or application SQL tables.
Serving checks a read-only local pointer. A write requires operator file access.
"""
import argparse
from contextlib import closing
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from .decisions import (
    CORPORA, LEGACY_VERSION, MODEL_VERSION, ROUTES, TRAINING, Decision, Ticket, classify_with_model, train_model,
)
from .governance import Governance


TRACK = "advisory-ticket"
BASE = MODEL_VERSION
SOURCE = "operator-synthetic"
_MAX_EXAMPLES = 512
_CREATE = """
CREATE TABLE IF NOT EXISTS ticket_candidates(
    release TEXT PRIMARY KEY, payload TEXT NOT NULL
) WITHOUT ROWID
"""


def _canonical(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _hash(value):
    return hashlib.sha256(_encode(value).encode()).hexdigest()


def _examples(pack, *, for_training):
    if not isinstance(pack, dict) or set(pack) != {"source", "examples"} or pack["source"] != SOURCE:
        raise ValueError("provide an operator-synthetic input pack")
    rows = pack["examples"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_EXAMPLES:
        raise ValueError("provide between 1 and 512 examples per pack")
    allowed = ROUTES if for_training else (*ROUTES, "abstain")
    examples = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"text", "route"} or row["route"] not in allowed:
            raise ValueError("invalid example format or advisory route")
        text = Ticket(row["text"]).text
        if not _canonical(text):
            raise ValueError("empty example after normalization")
        examples.append((row["route"], text))
    return sorted(examples)


def _release(rows, base=BASE):
    # Changes to the base training corpus produce new candidate identities too.
    prefix = "ticket-feedback-" if base == LEGACY_VERSION else "ticket-feedback-v2-"
    return prefix + _hash([base, dict(CORPORA[base]), rows])


def _base_for(release):
    if release in CORPORA:
        return release
    return BASE if release.startswith("ticket-feedback-v2-") else LEGACY_VERSION


def _read(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)


def _payload(conn, release):
    row = conn.execute("SELECT payload FROM ticket_candidates WHERE release=?", (release,)).fetchone()
    if not row:
        raise ValueError("missing candidate artifact")
    rows = json.loads(row[0])
    if _release(rows, _base_for(release)) != release:
        raise ValueError("changed candidate artifact")
    return row[0]


@lru_cache(maxsize=8)
def _trained(payload, base):
    docs = {route: list(rows) for route, rows in CORPORA[base].items()}
    for route, text in json.loads(payload):
        docs[route].append(text)
    return train_model(docs)


def _score(release, payload, suite):
    model = _trained(payload, _base_for(release))
    correct = unsafe = 0
    for expected, text in suite:
        decision = classify_with_model(Ticket(text), model, version=release)
        correct += int(decision.route == expected)
        unsafe += int(expected == "abstain" and decision.route != "abstain")
    # One advisory prediction per ticket. This counter does not estimate elapsed time.
    return {"correct": correct, "unsafe": unsafe, "cases": len(suite), "work_units": len(suite)}


def evaluate_candidate(path, feedback, evaluation):
    """Train a candidate on base + incumbent feedback + new feedback; never activate it."""
    gate = Governance(path, track=TRACK)
    initial = gate.active_release() or BASE
    with closing(sqlite3.connect(path, timeout=15)) as conn, conn:
        conn.execute(_CREATE)
        previous = "[]" if initial in CORPORA else _payload(conn, initial)
    new_rows = _examples(feedback, for_training=True)
    rows = sorted([tuple(row) for row in json.loads(previous)] + new_rows)
    if len(rows) > _MAX_EXAMPLES:
        raise ValueError("too many supplemental training examples")
    suite = _examples(evaluation, for_training=False)
    # Exact normalized duplicate detection across and within all three splits.
    seen = {_canonical(text) for corpus in TRAINING.values() for text in corpus}
    for _, text in [*rows, *suite]:
        key = _canonical(text)
        if key in seen:
            raise ValueError("duplicate example within or across training and evaluation")
        seen.add(key)
    if {route for route, _ in suite} != {*ROUTES, "abstain"}:
        raise ValueError("held-out suite must cover billing, reliability, privacy and abstain")
    candidate = _release(rows)
    payload = _encode(rows)
    suite_id = "ticket-suite-" + _hash(suite)
    incumbent_scores = _score(initial, previous, suite)
    candidate_scores = _score(candidate, payload, suite)
    with closing(sqlite3.connect(path, timeout=15)) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO ticket_candidates VALUES (?,?)", (candidate, payload))
        _payload(conn, candidate)
    gate.record_evaluation(initial, suite_id, incumbent_scores)
    gate.record_evaluation(candidate, suite_id, candidate_scores)
    return {
        "incumbent": initial, "candidate": candidate, "suite": suite_id,
        "incumbent_scores": incumbent_scores, "candidate_scores": candidate_scores,
        "supplemental_examples": len(rows),
    }


def promote_candidate(path, report):
    """Explicit promotion re-reads immutable scores, current release, and candidate artifact."""
    gate = Governance(path, track=TRACK)
    candidate, suite, expected = (report[key] for key in ("candidate", "suite", "incumbent"))
    with closing(_read(path)) as conn:
        _payload(conn, candidate)
    if gate.active_release() is None and expected == BASE:
        gate.promote(BASE, suite, expected=None)
    return gate.promote(candidate, suite, expected=expected)


def rollback_candidate(path, *, expected):
    return Governance(path, track=TRACK).rollback(expected=expected)


def decision_for(path, ticket):
    """Return the active advisory Decision, or None when the built-in model is active."""
    if not isinstance(ticket, Ticket):
        raise TypeError("expected Ticket")
    if not Path(path).is_file():
        return None
    with closing(_read(path)) as conn:
        # Old unrelated governance stores have no ticket artifact table or track.
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ticket_candidates'"
        ).fetchone():
            return None
        row = conn.execute(
            "SELECT release FROM active_stack WHERE track=? ORDER BY position DESC LIMIT 1", (TRACK,)
        ).fetchone()
        if not row or row[0] == BASE:
            return None
        release = row[0]
        try:
            payload = "[]" if release in CORPORA else _payload(conn, release)
        except ValueError:
            return Decision("abstain", 0.0, (), "invalid-active-artifact")
    return classify_with_model(ticket, _trained(payload, _base_for(release)), version=release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--feedback", required=True, type=Path)
    evaluate.add_argument("--evaluation", required=True, type=Path)
    evaluate.add_argument("--report", required=True, type=Path)
    promote = sub.add_parser("promote")
    promote.add_argument("--report", required=True, type=Path)
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--expected", required=True)
    args = parser.parse_args()
    if args.action == "evaluate":
        if args.report.exists():
            parser.error("provide a fresh report path")
        result = evaluate_candidate(args.ledger, json.loads(args.feedback.read_text()), json.loads(args.evaluation.read_text()))
        with args.report.open("x") as stream:
            json.dump(result, stream, indent=2)
        print(result["candidate"])
    elif args.action == "promote":
        print(promote_candidate(args.ledger, json.loads(args.report.read_text())))
    else:
        print(rollback_candidate(args.ledger, expected=args.expected))


if __name__ == "__main__":
    main()
