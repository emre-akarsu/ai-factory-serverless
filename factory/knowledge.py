"""Small-corpus lexical search and one-hop retrieval over a curated, directed graph.

Callers supply one authorized snapshot. Only edge endpoints present in that snapshot
can contribute evidence. Ranking is recomputed per call to keep scope explicit.
"""

from collections import Counter
from math import log1p
import re
import unicodedata


_STOP = frozenset(
    "a an and are as at be by can did do does for from has how i in is it "
    "me of on or our please show tell that the their this to us was what "
    "when where which who with would you".split()
)
_RELATIONS = {
    "owner": {"own", "owns", "owned", "owner", "owners", "ownership", "responsible"},
    "dependency": {"depend", "depends", "dependency", "dependencies", "requires", "required"},
    "contact": {"contact", "contacts", "contacted", "escalate", "escalates", "escalation"},
    "relationship": {"connected", "linked", "related", "relationship", "relationships"},
}
_LIMIT = 4


def _tokens(value):
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.findall(r"[^\W_]+", normalized, flags=re.UNICODE)


def search(prompt, documents, edges, *, rag=True, graph=True):
    """Return at most four cited, ranked evidence items. An empty list means abstain.

    Each document has a unique string id, text and optional list of tag strings.
    Edges require source and target IDs, with an optional relation label. Untyped
    edges are eligible for relational questions. Typed edges must match the intent
    or a generic relationship question. Results expose the route, not confidence.
    """
    if not rag:
        return []
    query = set(_tokens(prompt)) - _STOP
    if not query:
        return []

    corpus = {}
    counts = {}
    frequencies = Counter()
    for doc in documents:
        key = doc["id"]
        if not isinstance(key, str) or not key or key in corpus:
            raise ValueError("Documents must have unique non-empty string IDs")
        corpus[key] = doc["text"]
        terms = Counter(_tokens(doc["text"]))
        # IDs and curated tags carry more retrieval signal than an incidental term.
        terms.update(_tokens(" ".join([key, *doc.get("tags", [])])) * 2)
        counts[key] = terms
        frequencies.update(terms.keys())
    if not corpus:
        return []

    sizes = {key: sum(terms.values()) for key, terms in counts.items()}
    average = sum(sizes.values()) / len(sizes) or 1
    idf = {
        word: log1p((len(corpus) - frequencies[word] + 0.5) / (frequencies[word] + 0.5))
        for word in query
    }

    def rank(words):
        scored = []
        for key, terms in counts.items():
            norm = 1.2 * (0.25 + 0.75 * sizes[key] / average)
            score = sum(
                idf[word] * terms[word] * 2.2 / (terms[word] + norm)
                for word in sorted(words.intersection(terms))
            )
            if score > 0:
                scored.append((score, key))
        return sorted(scored, key=lambda item: (-item[0], item[1]))

    ranked = rank(query)
    lexical = [
        {"id": key, "text": corpus[key], "method": "lexical", "score": round(score, 6)}
        for score, key in ranked[:_LIMIT]
    ]
    intents = {name for name, phrases in _RELATIONS.items() if query & phrases}
    if not graph or not intents:
        return lexical
    relation_terms = set().union(*(_RELATIONS[name] for name in intents))
    anchors = rank(query - relation_terms)
    if not anchors:
        return lexical

    # One seed and one hop keep breadth bounded and citations attributable.
    _, seed = anchors[0]
    question = " ".join(_tokens(prompt))
    reverse = (
        ("dependency" in intents and re.search(r"^(?:what|which|who) (?:[\w ]+ )?(?:depends on|requires) ", question))
        or ("owner" in intents and re.search(r"^(?:what|which) (?:[\w ]+ )?(?:does|do) .+ own$", question))
    )
    neighbors = {}
    for edge in edges:
        source, target = edge["source"], edge["target"]
        if reverse:
            source, target = target, source
        if source != seed or target == seed or target not in corpus:
            continue
        label = edge.get("relation", "")
        if label and "relationship" not in intents:
            label_tokens = set(_tokens(label))
            if not label_tokens.intersection(relation_terms):
                continue
        # Prefer a matching named relation over an untyped edge, then use ID.
        neighbors[target] = max(neighbors.get(target, 0), int(bool(label)))
    if not neighbors:
        return lexical

    selected = sorted(neighbors, key=lambda key: (-neighbors[key], key))[:_LIMIT - 1]
    result = [
        {"id": key, "text": corpus[key], "method": "graph", "via": seed}
        for key in selected
    ]
    by_id = {item["id"]: item for item in lexical}
    seed_item = by_id.get(seed)
    if seed_item is None:
        seed_item = {"id": seed, "text": corpus[seed], "method": "lexical",
                     "score": round(anchors[0][0], 6)}
    result.append(seed_item)
    included = set(selected) | {seed}
    result.extend(item for item in lexical if item["id"] not in included)
    return result[:_LIMIT]
