"""Tenant/app/subject-scoped, revision-bound evidence paths for structured fact sheets.

The caller authenticates the scope. Each UTF-8 line may state one fact in the
small supported grammar. A write replaces a document's current revision in memory.
"""
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import re
from threading import RLock

from .library import hybrid_search


_VERBS = {"depends on": "depends", "is maintained by": "owner", "pages": "contact"}
_LINE = re.compile(r"(?P<source>[^.\r\n]+?) (?P<verb>depends on|is maintained by|pages) (?P<target>[^.\r\n]+)\.")
_RELATIONS = frozenset(_VERBS.values())
MAX_HOPS = 4


@dataclass(frozen=True)
class Citation:
    scope: tuple[str, str, str]
    document: str
    revision: str
    start: int
    end: int
    quote: str


@dataclass(frozen=True)
class Edge:
    source: str
    relation: str
    target: str
    citation: Citation


@dataclass(frozen=True)
class Document:
    raw: bytes
    revision: str
    edges: tuple[Edge, ...]


def _scope(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(isinstance(part, str) and part.strip() for part in value)):
        raise ValueError("A tenant, application and subject are required")
    return tuple(value)


def _read(document, scope, raw):
    raw.decode("utf-8")  # Reject the entire write if any bytes are malformed.
    digest = sha256(raw).hexdigest()
    offset = 0
    edges = []
    for line in raw.splitlines(keepends=True):
        body = line.rstrip(b"\r\n")
        text = body.decode("utf-8")
        match = _LINE.fullmatch(text)
        if match:
            citation = Citation(scope, document, digest, offset, offset + len(body), text)
            edges.append(Edge(match["source"], _VERBS[match["verb"]], match["target"], citation))
        offset += len(line)
    return Document(raw, digest, tuple(edges))


class LineageGraph:
    """Single-process current-revision index. Queries hold a consistent scoped view."""

    def __init__(self):
        self._documents = {}
        self._lock = RLock()

    def put(self, scope, document, raw):
        scope = _scope(scope)
        if not isinstance(document, str) or not document or not isinstance(raw, bytes):
            raise ValueError("A document ID and UTF-8 source bytes are required")
        entry = _read(document, scope, raw)
        with self._lock:
            self._documents.setdefault(scope, {})[document] = entry
        return entry.revision

    def delete(self, scope, document):
        with self._lock:
            return self._documents.get(_scope(scope), {}).pop(document, None) is not None

    def resolve(self, scope, citation):
        """Return a currently indexed matching fact line, or None for an invalid reference."""
        scope = _scope(scope)
        try:
            if isinstance(citation, dict):
                citation = Citation(**citation)
            if (not isinstance(citation, Citation) or not isinstance(citation.document, str)
                    or type(citation.start) is not int or type(citation.end) is not int):
                return None
            citation = replace(citation, scope=_scope(citation.scope))
        except (TypeError, ValueError):
            return None
        with self._lock:
            entry = self._documents.get(scope, {}).get(citation.document)
            if (entry is None or citation.scope != scope or citation.revision != entry.revision
                    or not any(edge.citation == citation for edge in entry.edges)):
                return None
            segment = entry.raw[citation.start:citation.end]
            return segment if segment == citation.quote.encode("utf-8") else None

    def query(self, scope, prompt, anchor, steps, *, text_only=False):
        """Answer a bounded, singular directed-path question using a caller-supplied plan.

        Text-only mode ranks the same authorized fact sheets using the application's
        sparse hybrid search with graph traversal off. Both arms can join every
        exact fact in their candidate set, and both verify live source bytes.
        """
        scope = _scope(scope)
        if not isinstance(anchor, str) or not anchor.strip() or not 1 <= len(steps) <= MAX_HOPS:
            raise ValueError("A nonempty anchor and one to four traversal steps are required")
        if any(rel not in _RELATIONS or direction not in ("out", "in") for rel, direction in steps):
            raise ValueError("Unknown relation or direction")
        with self._lock:
            docs = self._documents.get(scope, {})
            if text_only:
                corpus = [{"id": name, "text": doc.raw.decode()} for name, doc in docs.items()]
                hits = hybrid_search(prompt, corpus, (), graph=False)
                candidates = {h["id"]: docs[h["id"]] for h in hits}
            else:
                candidates = docs
            edges = [edge for doc in candidates.values() for edge in doc.edges]
            current = anchor
            seen = {anchor}
            path = []
            blocking_evidence = []
            def outcome(status, answer=None):
                return {"status": status, "answer": answer, "path": path, "blocking_evidence": blocking_evidence,
                        "candidate_documents": len(candidates),
                        "candidate_source_bytes": sum(len(doc.raw) for doc in candidates.values()),
                        "cited_bytes": sum(h["citation"]["end"] - h["citation"]["start"] for h in (*path, *blocking_evidence))}
            for relation, direction in steps:
                matches = {}
                for edge in edges:
                    start, end = (edge.source, edge.target) if direction == "out" else (edge.target, edge.source)
                    if start == current and edge.relation == relation:
                        matches.setdefault(end, []).append(edge.citation)
                if not matches:
                    return outcome("no_evidence")
                hops = []
                for neighbor in sorted(matches):
                    citation = min(matches[neighbor], key=lambda c: (c.document, c.start))
                    if self.resolve(scope, citation) is None:
                        return outcome("invalid_citation")
                    hops.append({"from": current, "relation": relation, "direction": direction,
                                 "to": neighbor, "citation": asdict(citation)})
                if len(hops) > 1:
                    blocking_evidence.extend(hops)
                    return outcome("conflict")
                hop = hops[0]
                neighbor = hop["to"]
                if neighbor in seen:
                    blocking_evidence.append(hop)
                    return outcome("cycle")
                path.append(hop)
                seen.add(neighbor)
                current = neighbor
            return outcome("answered", current)


@dataclass(frozen=True)
class ColumnRun:
    job: str
    output: str
    value: int
    inputs: tuple[Citation, Citation]


class ColumnLedger:
    """Record two-input integer subtraction in one accounting period from named column snapshots.

    Each submitted UTF-8 line has the form column=integer. The caller supplies
    the business meaning, unit and period; upstream data aggregation is external.
    """

    def __init__(self):
        self._tables = {}
        self._runs = {}
        self._lock = RLock()

    def publish(self, scope, dataset, raw):
        scope = _scope(scope)
        if not isinstance(dataset, str) or not re.fullmatch(r"[a-z]\w*\.[a-z]\w*", dataset):
            raise ValueError("Expected namespace.dataset")
        revision = sha256(raw).hexdigest()
        columns = {}
        offset = 0
        for line in raw.splitlines(keepends=True):
            body = line.rstrip(b"\r\n")
            text = body.decode("utf-8")
            match = re.fullmatch(r"([a-z]\w*)=(-?\d+)", text, re.ASCII)
            if not match or match[1] in columns:
                raise ValueError("Expected unique column=integer lines")
            reference = Citation(scope, dataset, revision, offset, offset + len(body), text)
            columns[match[1]] = (int(match[2]), reference)
            offset += len(line)
        with self._lock:
            self._tables[scope, dataset] = columns

    def _column(self, scope, qualified):
        dataset, _, name = qualified.rpartition(".")
        return self._tables.get((scope, dataset), {}).get(name)

    def subtract(self, scope, job, output, gross, adjustment):
        """Execute a job reading the exact named columns and record its successful observation."""
        scope = _scope(scope)
        if not job or not re.fullmatch(r"[a-z]\w*\.[a-z]\w*\.[a-z]\w*", output):
            raise ValueError("Job revision and namespace.dataset.output are required")
        with self._lock:
            inputs = [self._column(scope, qualified) for qualified in (gross, adjustment)]
            if None in inputs:
                raise ValueError("An input column is missing")
            left, right = inputs
            run = ColumnRun(job, output, left[0] - right[0], (left[1], right[1]))
            self._runs[scope, output] = run
            return run.value

    def _lineage(self, scope, run, check_revision):
        parents = []
        stale = []
        for citation in run.inputs:
            name = citation.quote.partition("=")[0]
            qualified = citation.document + "." + name
            current = self._column(scope, qualified)
            if check_revision and (current is None or current[1] != citation):
                stale.append(qualified)
            parents.append({"column": qualified, "citation": asdict(citation)})
        return {"status": "stale" if stale else "current", "job": run.job, "operation": "subtract",
                "output": run.output, "value": None if stale else run.value, "parents": parents, "stale": stale}

    def upstream(self, scope, output, *, check_revision=True):
        scope = _scope(scope)
        with self._lock:
            run = self._runs.get((scope, output))
            return self._lineage(scope, run, check_revision) if run else {"status":"missing"}

    def downstream(self, scope, column, *, dataset_only=False):
        """Name all registered output columns affected by a source, including stale consumers."""
        scope = _scope(scope)
        dataset, _, name = column.rpartition(".")
        with self._lock:
            matches = []
            for (tenant_scope, output), run in self._runs.items():
                if tenant_scope != scope:
                    continue
                for ref in run.inputs:
                    if ref.document == dataset and (dataset_only or ref.quote.partition("=")[0] == name):
                        matches.append({"output":output, "job":run.job})
                        break
            return sorted(matches, key=lambda row:row["output"])
