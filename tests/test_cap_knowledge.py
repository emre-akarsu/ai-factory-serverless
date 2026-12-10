import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from benchmarks import cap_knowledge
from lab_knowledge import (
    Fact, IndexReleases, VisualLibrary, color_regions, experiment_arm,
    historical_neighbors, parse_passages, select_retrieval_policy,
)


class KnowledgePrimitives(unittest.TestCase):
    def test_trace_exact_source_bytes_and_rights(self):
        raw = "piñata\r\n\r\nλ".encode()
        passages = parse_passages("paper", raw, permitted=True)
        self.assertEqual([p.line for p in passages], [1, 3])
        self.assertEqual([p.revision for p in passages], [hashlib.sha256(raw).hexdigest()] * 2)
        for passage in passages:
            self.assertEqual(raw[passage.start:passage.end].decode(), passage.text)
        with self.assertRaises(PermissionError):
            parse_passages("paper", raw, permitted=False)
        with self.assertRaises(UnicodeDecodeError):
            parse_passages("paper", bytes([255]), permitted=True)

    def test_temporal_graph_accounts_for_late_corrections(self):
        facts = [Fact("X", "lead", "D", 1, 5, 1), Fact("X", "lead", "E", 1, 5, 6),
                 Fact("Y", "lead", "G", 1, 5, 2)]
        def get(valid, known):
            return historical_neighbors(facts, "X", "lead", valid_at=valid, known_at=known)
        self.assertEqual(get(1, 1), ["D"])
        self.assertEqual(get(4, 5), ["D"])
        self.assertEqual(get(4, 6), ["E"])
        self.assertEqual(get(5, 6), [])
        self.assertEqual(get(4, 0), [])

    def test_binary_raster_decoding_and_scoped_search(self):
        raw = b"P6\n2 2\n255\n" + bytes([7, 7, 7, 0, 0, 236, 21, 21, 21, 7, 7, 7])
        swatches = color_regions(raw)
        self.assertEqual([(s.color, s.bounds) for s in swatches], [("blue", (1, 0, 2, 1))])
        library = VisualLibrary()
        with self.assertRaises(PermissionError):
            library.add("acme", "LED", "charger", raw, permitted=False)
        self.assertIsNone(library.search("acme", "blue charger"))
        library.add("acme", "LED", "charger", raw, permitted=True)
        self.assertEqual(library.search("acme", "blue charger"), {
            "source": "LED", "bounds": [1, 0, 2, 1], "sha256": hashlib.sha256(raw).hexdigest(),
        })
        self.assertIsNone(library.search("another", "blue charger"))
        for malformed in [b"P3\n2 2\n255\n", raw[:-1], raw+b"x", b"P6\n9999 9999\n255\n"]:
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    color_regions(malformed)

    def test_persistent_index_versions(self):
        docs = [{"id":"q", "text":"Retain records."}, {"id":"w", "text":"Replace gasket."}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "versions.sqlite"
            index = IndexReleases(path)
            self.assertIsNone(index.lookup("records"))
            old = index.stage(docs, vector=False)
            self.assertEqual(old, index.stage(reversed(docs), vector=False))
            new = index.stage(docs, vector=True)
            self.assertNotEqual(old, new)
            with self.assertRaises(ValueError):
                index.stage([docs[0], docs[0]], vector=False)
            index.activate(old, expected=None)
            with self.assertRaises(KeyError):
                index.activate("absent", expected=old)
            with self.assertRaises(ValueError):
                index.activate(new, expected=None)
            index = IndexReleases(path)
            self.assertEqual(index.lookup("gasket"), "w")
            index.activate(new, expected=old)
            index.activate(old, expected=new)
            self.assertEqual(index.lookup("records"), "q")

    def test_stable_consented_assignment(self):
        def assign(subject, pct, consent=True):
            return experiment_arm("trial", "acme", subject, consent=consent, rollout_percent=pct)
        first = [assign(str(i), 50) for i in range(80)]
        self.assertEqual(set(first), {"control", "candidate"})
        self.assertEqual(first, [assign(str(i), 50) for i in range(80)])
        self.assertEqual(assign("sample", 100, False), "excluded")
        for bad in [True, -1, 101, 5.5]:
            with self.assertRaises(ValueError):
                assign("sample", bad)

    def test_policy_selection_tie_and_no_cases(self):
        docs = [{"id": "help", "text": "guide"}]
        self.assertEqual(select_retrieval_policy(docs, [("guide", "help")]),
                         ("lexical", {"lexical": 1, "hybrid": 1}))
        with self.assertRaises(ValueError):
            select_retrieval_policy(docs, [])

    def test_disposable_trials_and_outcomes(self):
        rows = cap_knowledge.run()
        self.assertEqual([r["id"] for r in rows], list(range(27, 36)) + list(range(43, 49)))
        self.assertTrue(json.dumps(rows, allow_nan=False))
        for row in rows:
            self.assertTrue(row["method"] and row["implementation"] and row["limitations"])
            self.assertGreaterEqual(len(row["cases"]), 2)
            self.assertTrue(any("baseline" in c and c["baseline"]["method"] for c in row["cases"]))
            for case in row["cases"]:
                with self.subTest(row=row["id"], case=case["name"]):
                    self.assertEqual(case["passed"], case["actual"] == case["expected"])
                    if case.get("gate", True):
                        self.assertTrue(case["passed"])
        ranking = next(row for row in rows if row["id"] == 30)
        self.assertTrue(all("baseline" in case and not case["gate"] for case in ranking["cases"]))


if __name__ == "__main__":
    unittest.main()
