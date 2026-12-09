"""Offline support assistant: authorized operations plus evidence-grounded extractive QA."""
from dataclasses import asdict, dataclass, fields
from hashlib import sha256
import json
from pathlib import Path
import re
import time
import unicodedata

from .actions import guard, invoke
from .library import Library, hybrid_search
from .store import Store


@dataclass(frozen=True)
class Features:
    rag: bool = True
    graph: bool = True
    vector: bool = True
    decision: bool = True
    memory: bool = True
    cache: bool = True
    guardrails: bool = True
    skills: bool = True
    mcp: bool = True
    a2a: bool = True
    loop: bool = True
    explain: bool = True


UNKNOWN = "I don't have enough evidence to answer that question."
CATALOG = Path(__file__).with_name("catalog.json")
_WRITE = re.compile(r"remember my region is ([\w \-]{1,48})[.!]?", re.I)
_SAVE = re.compile(r"(?:please )?(?:keep|save) ([\w \-]{1,48}) as my region[.!]?", re.I)
_READ = re.compile(r"(?:what is my region|which region did i ask you to remember)[?.!]?", re.I)
_RELATIONAL = re.compile(r"\b(owns?|owner|depends?|responsible)\b", re.I)
_IGNORE = set("what which who whom where is are its the an a of for to on in my me does how has do did it with that verify please tell long much many".split())


def from_manifest(path):
    """Apply a developer-controlled deploy profile. Security checks stay enabled."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != {"features"} or not isinstance(raw["features"], dict):
        raise ValueError("manifest requires a features object")
    allowed = {f.name for f in fields(Features)} - {"guardrails"}
    for name, value in raw["features"].items():
        if name not in allowed or type(value) is not bool:
            raise ValueError("unknown feature or invalid toggle")
    return Features(**raw["features"])


def _extract(question, hits, catalog):
    """Select a source sentence only when anchored by a supported entity and attribute."""
    if not hits:
        return None
    hit = hits[0]
    # A primary contact or an unconditional rule is insufficient evidence for
    # a substitute, exception or conditional policy. Preserve abstention even
    # when the retriever found the right entity or a graph neighbor.
    text = hit["text"].casefold()
    words = set(re.findall(r"\w+", text))
    qualifiers = {"deputy", "substitute", "alternate", "backup", "secondary", "replacement"}
    if (set(re.findall(r"\w+", question.casefold())) & qualifiers) - words:
        return None
    condition = re.search(r"\S\s+\b(?:when|if|unless|while|during|except)\s+(.+)", question, re.I)
    if condition:
        conditions = set(re.findall(r"\w+", condition[1].casefold())) - _IGNORE
        if conditions - words:
            return None
    if hit["method"] == "graph":
        if hit.get("via") not in {x["id"] for x in hits}:
            return None
        return hit
    if _RELATIONAL.search(question):
        return None
    terms = set(re.findall(r"\w+", question.lower())) - _IGNORE
    doc = catalog[hit["id"]]
    vocabulary = set(re.findall(r"\w+", " ".join([doc["text"], *doc.get("tags", [])]).lower()))
    # A calendar expiry requires a dated event. A duration alone cannot support it.
    if re.search(r"\b(date|expires?|expiration|expiry|calendar|deadline)\b", question, re.I):
        if not re.search(r"\b(19|20)\d{2}\b", doc["text"]):
            return None
    if hit["method"] == "hybrid" and hit.get("concepts") and doc.get("trust") == "untrusted_evidence":
        return hit
    anchor = doc["id"].removeprefix("private:").lower()
    if anchor not in question.casefold() or not ((terms - {anchor}) & vocabulary):
        return None
    if (terms - {doc["id"]} - vocabulary) & {"password", "price", "secret", "key", "pin", "budget", "address", "owner"}:
        return None
    return hit


class Engine:
    def __init__(self, db_path, *, catalog_path=CATALOG):
        from .control import Control
        self.store = Store(db_path)
        self.control = Control(self.store)
        self.library = Library(self.store)
        data = Path(catalog_path).read_bytes()
        catalog = json.loads(data)
        self.docs = catalog["documents"]
        self.edges = catalog["edges"]
        self.records = {doc["id"]: doc for doc in self.docs}
        self.revision = sha256(data).hexdigest()
        self.db_path = db_path

    def close(self):
        self.store.close()

    def forget(self, *, tenant, app, user):
        self.store.forget(tenant, app, user)

    def ask(self, prompt, *, tenant="demo", app="ops", user="tester", features=Features()):
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 2000:
            raise ValueError("prompt must contain between 1 and 2000 characters")
        if not all(isinstance(v, str) and 0 < len(v.strip()) <= 160 for v in (tenant, app, user)):
            raise ValueError("invalid authenticated scope")
        prompt = unicodedata.normalize("NFKC", prompt).strip()
        scope = (tenant, app, user)
        started = time.monotonic()
        trace = []
        def finish(answer, *, citations=(), blocked=False, cached=False, model_calls=0, **extra):
            self.store.audit(*scope, "ask", {"blocked":blocked, "cache_hit":cached, "steps":len(trace),
                "latency_ms":round((time.monotonic()-started)*1000, 3)})
            return dict(answer=answer, citations=list(citations) if features.explain else [],
                        trace=trace.copy() if features.explain else [], cached=cached, blocked=blocked,
                        model_calls=model_calls, **extra)
        reason = guard(prompt) if features.guardrails else None
        if reason:
            trace.append("policy-denied")
            return finish("Request blocked by the input policy.", blocked=True)
        trace.append("admitted")
        operation = self.library.invoke(*scope, prompt) or self.control.invoke(*scope, prompt)
        if operation:
            trace.extend([operation["component"],operation.get("operation", operation["component"])])
            return finish(operation["answer"])
        write = _WRITE.fullmatch(prompt) or _SAVE.fullmatch(prompt)
        if write or _READ.fullmatch(prompt):
            trace.append("memory" if features.memory else "memory-disabled")
            if not features.memory:
                return finish("Memory is disabled.")
            if write:
                value = write[1].strip()
                self.store.put_memory(*scope,"region",value)
                return finish(f"I saved your region as {value}.")
            region = self.store.get_memory(*scope,"region")
            return finish(f"Your saved region is {region}." if region else "I have no saved region for you.")
        def classify_ticket(ticket):
            from .decisions import classify
            from .learning import decision_for
            active = decision_for(str(self.db_path) + ".governance.sqlite", ticket)
            if active is not None:
                trace.append("release:" + active.version)
                return active
            return classify(ticket)
        action = invoke(prompt, skills=features.skills, mcp=features.mcp, a2a=features.a2a,
                        decision=features.decision, classifier=classify_ticket)
        if action:
            trace.extend([action["component"],action["operation"]])
            return finish(action["answer"], model_calls=int(action["component"] == "decision"))
        # Bind read caches to the complete authorized snapshot. State-changing routes bypass it.
        overlay = self.library.snapshot(*scope) if features.rag else {"documents": [], "edges": [], "revision": "off"}
        docs = self.docs + overlay["documents"]
        records = {doc["id"]: doc for doc in docs}
        material = ["extractive-v2", self.revision, overlay["revision"], asdict(features), prompt.casefold()]
        key = sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
        cached = self.store.get_cache(*scope, key) if features.cache else None
        if cached is not None:
            trace.extend(cached["evidence_trace"] + ["cache-hit"])
            return finish(cached["answer"], citations=cached["sources"], cached=True)
        hits = hybrid_search(prompt, docs, self.edges + overlay["edges"], rag=features.rag, graph=features.graph, vector=features.vector)
        evidence = _extract(prompt, hits, records)
        evidence_trace = [hits[0]["method"]] if hits else []
        sources = []
        answer = UNKNOWN
        if evidence:
            sources = [evidence["id"]]
            if "via" in evidence:
                sources.append(evidence["via"])
            answer = evidence["text"]
            if records[evidence["id"]].get("trust") == "untrusted_evidence":
                answer = "Your document says: " + answer
            if features.loop:
                # One bounded verification pass inspects independently maintained source metadata.
                if any(records[key].get("status") == "disputed" for key in sources):
                    answer = "The evidence conflicts. A service owner needs to verify the current value."
                    evidence_trace.append("needs-review")
                else:
                    evidence_trace.append("verified")
        trace.extend(evidence_trace)
        if features.cache:
            self.store.put_cache(*scope, key, {"answer":answer,"sources":sources,"evidence_trace":evidence_trace}, 300)
        return finish(answer, citations=sources, model_calls=1)
