"""Subject-scoped private evidence and transparent small-corpus hybrid retrieval."""
from collections import Counter
import hashlib
import json
from math import sqrt
import re
import secrets
import time
import unicodedata

from .knowledge import search


_SLUG = r"[a-z][a-z0-9-]{0,39}"
_SCOPE = "tenant=? AND app=? AND subject=?"
_RETENTION = 30 * 24 * 3600
_MAX_DOCS = 100
_MAX_EDGES = 256
_TABLES = ("library_edges", "library_documents")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS library_documents (
    tenant TEXT, app TEXT, subject TEXT, slug TEXT, body TEXT NOT NULL,
    expires REAL NOT NULL, version TEXT NOT NULL, PRIMARY KEY(tenant,app,subject,slug)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS library_edges (
    tenant TEXT, app TEXT, subject TEXT, src TEXT, dst TEXT, relation TEXT,
    PRIMARY KEY(tenant,app,subject,src,dst,relation)
) WITHOUT ROWID;
"""


def forget_scope(conn, tenant, app, user):
    """Delete within the supplied transaction, including stores predating this plugin."""
    for table in _TABLES:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if exists:
            conn.execute(f"DELETE FROM {table} WHERE {_SCOPE}", (tenant, app, user))


class Library:
    def __init__(self, store, clock=time.time):
        self.store = store
        self.clock = clock
        with store._transaction() as conn:
            conn.executescript(_SCHEMA)

    @staticmethod
    def _params(tenant, app, user):
        params = (tenant, app, user)
        if not all(isinstance(item, str) and item.strip() and len(item) <= 512 for item in params):
            raise ValueError("invalid subject scope")
        return params

    def _purge(self, conn, params):
        expired = conn.execute(
            f"SELECT slug FROM library_documents WHERE {_SCOPE} AND expires<=?", (*params, self.clock())
        ).fetchall()
        for (slug,) in expired:
            self._delete(conn, params, slug)
        if expired:
            self._clear_cache(conn, params)

    @staticmethod
    def _clear_cache(conn, params):
        conn.execute(f"DELETE FROM cache WHERE {_SCOPE}", params)

    @staticmethod
    def _delete(conn, params, slug):
        conn.execute(f"DELETE FROM library_edges WHERE {_SCOPE} AND (src=? OR dst=?)", (*params, slug, slug))
        return conn.execute(f"DELETE FROM library_documents WHERE {_SCOPE} AND slug=?", (*params, slug)).rowcount

    def snapshot(self, tenant, app, user):
        params = self._params(tenant, app, user)
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._purge(conn, params)
            docs = conn.execute(
                f"SELECT slug,body,version FROM library_documents WHERE {_SCOPE} ORDER BY slug", params
            ).fetchall()
            links = conn.execute(
                f"SELECT src,dst,relation FROM library_edges WHERE {_SCOPE} ORDER BY src,dst,relation", params
            ).fetchall()
        # Only evidence fields reach the model. No roles, commands, tools or permissions are accepted.
        documents = [{"id": "private:" + slug, "text": body, "provenance": "subject_upload",
                      "trust": "untrusted_evidence", "version": version} for slug, body, version in docs]
        edges = [{"source": "private:" + src, "target": "private:" + dst, "relation": rel,
                  "provenance": "subject_assertion"} for src, dst, rel in links]
        revision = hashlib.sha256(json.dumps([[(d[0], d[2]) for d in docs], links],
                                              separators=(",", ":")).encode()).hexdigest()
        return {"documents": documents, "edges": edges, "revision": revision}

    def forget(self, tenant, app, user):
        params = self._params(tenant, app, user)
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            forget_scope(conn, *params)
            self._clear_cache(conn, params)

    def invoke(self, tenant, app, user, prompt):
        if not isinstance(prompt, str) or not re.match(r"^(add document|remove document|link documents)\b", prompt, re.I):
            return None
        params = self._params(tenant, app, user)
        add = re.fullmatch(rf"Add document ({_SLUG}):[ \t]+(.{{1,2048}})", prompt, re.I | re.ASCII | re.S)
        remove = re.fullmatch(rf"Remove document ({_SLUG})", prompt, re.I | re.ASCII)
        link = re.fullmatch(rf"Link documents ({_SLUG}) (owner|dependency|contact|relationship) ({_SLUG})",
                            prompt, re.I | re.ASCII)
        if not any((add, remove, link)):
            return self._reply(False, "Invalid private document command.")
        with self.store._transaction() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._purge(conn, params)
            if add:
                slug, body = add[1].lower(), add[2].strip()
                if not body or any(unicodedata.category(c) in {"Cc", "Cf"} and c not in "\n\r\t" for c in body):
                    return self._reply(False, "Invalid document text.")
                existing = conn.execute(f"SELECT 1 FROM library_documents WHERE {_SCOPE} AND slug=?",
                                        (*params, slug)).fetchone()
                count = conn.execute(f"SELECT COUNT(*) FROM library_documents WHERE {_SCOPE}", params).fetchone()[0]
                if not existing and count >= _MAX_DOCS:
                    return self._reply(False, "Private document limit reached.")
                conn.execute(
                    "INSERT INTO library_documents VALUES(?,?,?,?,?,?,?) ON CONFLICT(tenant,app,subject,slug) "
                    "DO UPDATE SET body=excluded.body, expires=excluded.expires, version=excluded.version",
                    (*params, slug, body, self.clock() + _RETENTION, secrets.token_hex(16)),
                )
                self._clear_cache(conn, params)
                return self._reply(True, f"Saved private:{slug}.")
            if remove:
                slug = remove[1].lower()
                if not self._delete(conn, params, slug):
                    return self._reply(False, "Private document not found.")
                self._clear_cache(conn, params)
                return self._reply(True, f"Removed private:{slug}.")
            src, rel, dst = [value.lower() for value in link.groups()]
            endpoints = conn.execute(f"SELECT COUNT(*) FROM library_documents WHERE {_SCOPE} AND slug IN (?,?)",
                                     (*params, src, dst)).fetchone()[0]
            if endpoints != 2:
                return self._reply(False, "Two distinct private endpoints in this scope are required.")
            args = (*params, src, dst, rel)
            existing = conn.execute(f"SELECT 1 FROM library_edges WHERE {_SCOPE} AND src=? AND dst=? AND relation=?",
                                    args).fetchone()
            if not existing:
                count = conn.execute(f"SELECT COUNT(*) FROM library_edges WHERE {_SCOPE}", params).fetchone()[0]
                if count >= _MAX_EDGES:
                    return self._reply(False, "Private edge limit reached.")
                conn.execute("INSERT INTO library_edges VALUES(?,?,?,?,?,?)", args)
                self._clear_cache(conn, params)
            return self._reply(True, f"Linked private:{src} to private:{dst}.")

    @staticmethod
    def _reply(ok, answer):
        return {"ok": ok, "answer": answer, "component": "library", "operation": "documents"}


# Curated English vocabulary for the local index. Evaluate changes on labeled fixtures.
# A concept index supports paraphrase equivalence even without literal overlap.
_CONCEPTS = {
    "retention": ("retention", "kept", "keep records", "stored for", "hold onto"),
    "refund": ("refund", "refunds", "refunded", "reimburse", "reimbursed", "reimbursement",
               "reimbursements", "money back", "return my money"),
    "downtime": ("outage", "downtime", "service interruption", "offline", "unavailable"),
    "recovery": ("recovery", "restore", "restoration", "bring back online"),
    "erase": ("erase", "erasure", "deletion", "remove permanently", "right to be forgotten"),
    "escalation": ("on call", "on-call", "duty engineer", "who to page", "escalation"),
    "receipt": ("receipt", "proof of purchase", "payment confirmation"),
}
_PATTERNS = {key: re.compile(r"\b(?:" + "|".join(re.escape(term) for term in terms) + r")\b")
             for key, terms in _CONCEPTS.items()}


# An excess charge alone could ask about accounting or prevention. Pair the payment
# with a request to recover it before expanding to reimbursement documents.
_EXCESS_PAYMENT = re.compile(
    r"\b(?:overpayments?|overpaid|overcharg(?:ed|es?)|(?:paid|charged) twice|paid (?:too much|in excess)|"
    r"(?:duplicate|extra|excess) (?:charges?|payments?))\b"
)
_RETURN_FUNDS = re.compile(
    r"\b(?:reclaim|recoup|recover|return)\s+(?:(?:my|the|an?|our|that|this|excess|extra|duplicate)\s+){0,3}"
    r"(?:funds|money|overpayments?|payments?|charges?|difference|amount)\b"
    r"|\b(?:money|funds|payments?|charges?|difference|amount)\s+(?:be\s+)?(?:back|returned)\b"
)


_DATA_OBJECT = r"(?:files?|logs?|records?|information|data)"
def _data_verb(verbs):
    return re.compile(r"\b(?:" + verbs + r")\b(?:[\s'’-]+\w+){0,4}[\s'’-]+" + _DATA_OBJECT + r"\b")

_DATA_ACTIONS = {
    "retention": _data_verb(r"retain(?:s|ed|ing)?|keep(?:s|ing)?"),
    "erase": _data_verb(r"delet(?:e|es|ed|ing)|eras(?:e|es|ed|ing)"),
}


def _vector(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    concepts = {key for key, pattern in _PATTERNS.items() if pattern.search(normalized)}
    concepts.update(key for key, pattern in _DATA_ACTIONS.items() if pattern.search(normalized))
    if _EXCESS_PAYMENT.search(normalized) and _RETURN_FUNDS.search(normalized):
        concepts.add("refund")
    features = Counter()
    for word in concepts:
        dimension = int.from_bytes(hashlib.blake2s(word.encode(), digest_size=2).digest(), "big")
        features[dimension] += 1
    length = sqrt(sum(n * n for n in features.values()))
    return concepts, {idx: val / length for idx, val in features.items()}


def hybrid_search(prompt, documents, edges, *, rag=True, graph=True, vector=True):
    """Lexical and graph ranking plus sparse concept cosine. Curated graph answers rank first."""
    lexical = search(prompt, documents, edges, rag=rag, graph=graph)
    if not rag or not vector or any(item["method"] == "graph" for item in lexical):
        return lexical
    concepts, query = _vector(prompt)
    if not query:
        return lexical
    ranked = {item["id"]: (1 / (index + 1), item) for index, item in enumerate(lexical)}
    for doc in documents:
        evidence, values = _vector(doc["text"])
        shared = sorted(concepts & evidence)
        if not shared:
            continue
        similarity = sum(weight * values.get(idx, 0) for idx, weight in query.items())
        overlap = ranked.get(doc["id"], (0, {}))[0]
        score = 1.25 * similarity + overlap
        ranked[doc["id"]] = (score, {"id": doc["id"], "text": doc["text"], "method": "hybrid",
                                    "score": round(score, 6), "concepts": shared,
                                    "provenance": doc.get("provenance", "catalog")})
    return [item for _, item in sorted(ranked.values(), key=lambda pair: (-pair[0], pair[1]["id"]))[:4]]
