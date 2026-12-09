import unittest

from factory.knowledge import search


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.docs = [
            {"id": "orion", "text": "Orion is the release service.", "tags": ["night sky"]},
            {"id": "tamsin", "text": "Tamsin Calder handles escalation."},
            {"id": "legacy", "text": "Archived weekend instructions."},
        ]
        self.edges = [{"source": "orion", "target": "tamsin", "relation": "owner"}]

    def test_graph_pair_and_citations(self):
        prompt = "Who owns Orion?"
        full = search(prompt, self.docs, self.edges)
        self.assertEqual(full[0], {"id": "tamsin", "text": self.docs[1]["text"],
                                   "method": "graph", "via": "orion"})
        self.assertEqual(full[1]["id"], "orion")
        self.assertEqual([r["id"] for r in search(prompt, self.docs, self.edges, graph=False)],
                         ["orion"])
        self.assertEqual(search(prompt, self.docs, self.edges, rag=False), [])

    def test_nonrelational_queries_use_only_lexical_evidence(self):
        found = search("Tell me about the night sky", self.docs, self.edges)
        self.assertEqual([doc["id"] for doc in found], ["orion"])
        self.assertGreater(found[0]["score"], 0)

    def test_empty_or_unknown_query_abstains(self):
        for query in ("", "the", "quokka"):
            self.assertEqual(search(query, self.docs, self.edges), [])
        self.assertEqual(search("Orion", [], []), [])

    def test_edge_cannot_resurface_an_unauthorized_target(self):
        result = search("Who owns Orion?", [self.docs[0]], self.edges)
        self.assertEqual([doc["id"] for doc in result], ["orion"])

    def test_expansion_honors_direction_and_relation(self):
        edges = [
            {"source": "legacy", "target": "orion", "relation": "owner"},
            {"source": "orion", "target": "legacy", "relation": "depends_on"},
        ]
        self.assertEqual(search("Who owns Orion?", self.docs, edges)[0]["id"], "orion")
        self.assertEqual(search("What depends on Orion?", self.docs, edges)[0]["id"], "orion")
        self.assertEqual(search("What depends on legacy?", self.docs, edges)[0]["id"], "orion")
        self.assertEqual(search("What does Tamsin own?", self.docs, self.edges)[0]["id"], "orion")
        self.assertEqual(search("What does Orion depend on?", self.docs, edges)[0]["id"], "legacy")

    def test_deterministic_one_hop_and_bounded_results(self):
        docs = self.docs + [{"id": "x"+str(i), "text": "unrelated"} for i in range(6)]
        edges = self.edges + [{"source": "orion", "target": "x"+str(i)} for i in range(6)]
        edges += [{"source": "tamsin", "target": "legacy"}] + self.edges
        first = search("Who owns ＯＲＩＯＮ?", docs, edges)
        self.assertEqual(first, search("Who owns Orion?", reversed(docs), reversed(edges)))
        self.assertEqual(len(first), 4)
        self.assertEqual(first[0]["id"], "tamsin")
        self.assertIn("orion", [r["id"] for r in first])
        self.assertNotIn("legacy", [r["id"] for r in first])

    def test_duplicate_ids_fail_closed(self):
        with self.assertRaises(ValueError):
            search("Orion", [self.docs[0]] * 2, self.edges)
