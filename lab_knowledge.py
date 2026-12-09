"""Offline source-grounding, visual search, index releases and experiment primitives."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3

from factory.library import hybrid_search


def digest(data):
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Passage:
    source: str
    revision: str
    line: int
    start: int
    end: int
    text: str


def parse_passages(source, raw, *, permitted):
    """Return nonblank UTF-8 lines with byte offsets into a content-addressed source."""
    if not permitted:
        raise PermissionError("source rights do not permit indexing")
    if not source or len(raw) > 1_048_576:
        raise ValueError("invalid source or source exceeds 1 MiB")
    text = raw.decode("utf-8", "strict")
    version = digest(raw)
    passages = []
    start = 0
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        body = line.rstrip("\r\n")
        if body.strip():
            passages.append(Passage(source, version, number, start,
                                    start + len(body.encode()), body))
        start += len(line.encode())
    return passages


@dataclass(frozen=True)
class Fact:
    source: str
    relation: str
    target: str
    valid_from: int
    valid_until: int
    recorded_at: int


def historical_neighbors(facts, source, relation, *, valid_at, known_at):
    """Return targets in the newest known assertion for the requested valid instant."""
    rows = [f for f in facts if f.source == source and f.relation == relation
            and f.valid_from <= valid_at < f.valid_until and f.recorded_at <= known_at]
    if not rows:
        return []
    version = max(f.recorded_at for f in rows)
    return sorted({f.target for f in rows if f.recorded_at == version})


# Accept the canonical binary P6 header only. The binary payload can itself contain whitespace.
_HEADER = re.compile(rb"P6\n([1-9][0-9]{0,3}) ([1-9][0-9]{0,3})\n255\n")
_PALETTE = {"red": 0, "green": 1, "blue": 2}


@dataclass(frozen=True)
class Swatch:
    color: str
    bounds: tuple
    dominance: float


def color_regions(ppm):
    """Identify the dominant RGB channel in each quadrant, retaining source bounds."""
    match = _HEADER.match(ppm)
    if not match:
        raise ValueError("expected a binary P6 RGB raster")
    w, h = (int(n) for n in match.groups())
    raster = memoryview(ppm)[match.end():]
    if min(w, h) < 2 or w*h > 262144 or len(raster) != 3*w*h:
        raise ValueError("unexpected raster dimensions or length")
    regions = []
    for x1, x2 in ((0, w//2), (w//2, w)):
        for y1, y2 in ((0, h//2), (h//2, h)):
            sums = [0, 0, 0]
            for y in range(y1, y2):
                row = raster[3*(y*w+x1):3*(y*w+x2)]
                for ch in range(3):
                    sums[ch] += sum(row[ch::3])
            peak, second, _ = sorted(sums, reverse=True)
            dominance = (peak-second)/(255*(x2-x1)*(y2-y1))
            if dominance > 0.2:
                color = next(name for name, ch in _PALETTE.items() if sums[ch] == peak)
                regions.append(Swatch(color, (x1, y1, x2, y2), dominance))
    return regions


class VisualLibrary:
    """Text-to-image retrieval over opt-in synthetic images scoped to one principal."""
    def __init__(self):
        self._items = {}

    def add(self, scope, name, caption, ppm, *, permitted):
        if not permitted:
            raise PermissionError("image rights do not permit indexing")
        self._items[scope, name] = (caption, digest(ppm), color_regions(ppm))

    def search(self, scope, prompt):
        query = set(re.findall(r"\w+", prompt.casefold()))
        colors = query.intersection(_PALETTE)
        candidates = []
        for (owner, name), (caption, version, regions) in self._items.items():
            if owner != scope:
                continue
            overlap = len((query - set(_PALETTE)) & set(caption.casefold().split()))
            for r in regions:
                if r.color in colors:
                    candidates.append((overlap, r.dominance, name, r.bounds, version))
        if not candidates:
            return None
        _, _, name, bounds, version = sorted(candidates, key=lambda t: (-t[0], -t[1], t[2], t[3]))[0]
        return {"source": name, "bounds": list(bounds), "sha256": version}


class IndexReleases:
    """Keep immutable corpus+ranker versions and switch the active index atomically."""
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots(revision TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS active(slot INTEGER PRIMARY KEY CHECK(slot=1), revision TEXT NOT NULL);
            """)

    def stage(self, docs, *, vector):
        docs = sorted(docs, key=lambda d: d["id"])
        ids = [d["id"] for d in docs]
        if len(ids) != len(set(ids)) or not all(isinstance(d.get("text"), str) for d in docs):
            raise ValueError("document IDs must be unique and bodies must be text")
        raw = json.dumps({"vector": bool(vector), "docs": docs}, separators=(",", ":"), sort_keys=True)
        revision = digest(raw.encode())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?)", (revision, raw))
        return revision

    def activate(self, revision, *, expected):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM active WHERE slot=1").fetchone()
            if (row[0] if row else None) != expected:
                raise ValueError("active index changed")
            if not db.execute("SELECT 1 FROM snapshots WHERE revision=?", (revision,)).fetchone():
                raise KeyError("unknown index revision")
            db.execute("INSERT OR REPLACE INTO active VALUES(1,?)", (revision,))

    def lookup(self, query, *, revision=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            if revision is None:
                row = db.execute("SELECT revision FROM active WHERE slot=1").fetchone()
                if not row:
                    return None
                revision = row[0]
            row = db.execute("SELECT payload FROM snapshots WHERE revision=?", (revision,)).fetchone()
        if not row:
            raise KeyError("unknown index revision")
        payload = json.loads(row[0])
        hits = hybrid_search(query, payload["docs"], (), graph=False, vector=payload["vector"])
        return hits[0]["id"] if hits else None


def experiment_arm(experiment, tenant, subject, *, consent, rollout_percent):
    """Stable unit assignment shared across requests and independent of response quality."""
    if not all(isinstance(v, str) and v for v in (experiment, tenant, subject)):
        raise ValueError("assignment needs experiment, tenant and subject")
    if type(rollout_percent) is not int or not 0 <= rollout_percent <= 100:
        raise ValueError("rollout must be an integer percentage")
    if not consent:
        return "excluded"
    raw = json.dumps([experiment, tenant, subject], ensure_ascii=False, separators=(",", ":"))
    bucket = int(digest(raw.encode())[:16], 16) % 100
    return "candidate" if bucket < rollout_percent else "control"


def select_retrieval_policy(docs, development_cases):
    """Compare lexical/hybrid ranking on development cases; ties go to lexical search."""
    if not development_cases:
        raise ValueError("development cases cannot be empty")
    scores = {}
    for policy in ("lexical", "hybrid"):
        correct = 0
        for prompt, expected in development_cases:
            hits = hybrid_search(prompt, docs, (), graph=False, vector=policy == "hybrid")
            correct += (hits[0]["id"] if hits else None) == expected
        scores[policy] = correct
    selected = "hybrid" if scores["hybrid"] > scores["lexical"] else "lexical"
    return selected, scores
