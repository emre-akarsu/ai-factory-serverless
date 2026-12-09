import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks import dashboard


class Evidence(dict):
    """In-memory frozen output from two ablation repeats."""

    def __init__(self):
        conditions = ["full", "without_cache"]
        runs = []
        for condition in conditions:
            for trial in (2, 1):
                passed = condition == "full" and trial == 1
                runs.append({"case": "two-reads", "condition": condition, "trial": trial, "passed": passed,
                             "measured": {"output": {"cached": passed}}, "setup": [{}],
                             "failures": [] if passed else ["missing cache hit"]})
        super().__init__({
            "runs.json": runs,
            "summary.json": {"repeats": 2, "seed": 5, "trials": 4, "conditions": conditions,
                             "features": {"graph": True, "cache": True},
                             "metrics": {"two-reads": {"full": {"n": 2, "passes": 1},
                                                       "without_cache": {"n": 2, "passes": 0}}}},
        })


class DashboardContracts(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        (self.root / "benchmarks").mkdir()
        fixture = {"id": "two-reads", "target": "cache", "cohort": "development",
                   "prompt": "Read again", "checks": {"cached": True}}
        (self.root / "benchmarks/cases.json").write_text(json.dumps([fixture]))

    def test_partial_success_and_feature_subset_keep_every_observation(self):
        with patch.object(dashboard, "ROOT", self.root):
            cached, matrix = dashboard.ablations(Evidence())
        self.assertEqual(cached["slug"], "ablation-cache")
        case = cached["cases"][0]
        self.assertFalse(case["passed"])
        self.assertEqual([r["trials"] for r in case["actual"]["outcomes"]], [[1], [2]])
        self.assertEqual(case["actual"]["outcomes"][1]["failures"], ["missing cache hit"])
        self.assertEqual(case["baseline"]["actual"]["outcomes"][0]["trials"], [1, 2])
        self.assertEqual([m["value"] for m in cached["metrics"][:3]], [1, 0, 2])
        self.assertEqual(matrix["slug"], "ablation-matrix")

    def test_duplicate_repetition_rejected_even_when_pass_totals_match(self):
        evidence = Evidence()
        evidence["runs.json"][0]["trial"] = evidence["runs.json"][1]["trial"]
        with patch.object(dashboard, "ROOT", self.root), self.assertRaisesRegex(ValueError, "Inconsistent"):
            dashboard.ablations(evidence)

    def test_raw_baseline_preserves_abstention_and_normalized_verdict(self):
        raw = {"baseline_label": "Lexical search", "baseline": None, "expected": "policy"}
        normalized = dashboard.capability_case(raw)
        self.assertEqual(normalized["baseline"], {"actual": None, "passed": False, "method": "Lexical search"})
        self.assertIsNone(raw["baseline"])
        # A producer can use a predicate instead of equality to grade an observed structure.
        rich = {"expected": "safe", "baseline": {"actual": {"safe": True}, "passed": True}}
        self.assertEqual(dashboard.capability_case(rich)["baseline"], rich["baseline"])
        self.assertNotIn("baseline", dashboard.capability_case({"expected": None}))

    def test_catalog_aliases_cover_all_studio_features(self):
        aliases = dashboard.studio_reports()
        self.assertIn("guardrails", aliases)
        self.assertIn("ingest", aliases)
        for key, value in aliases.items():
            with self.subTest(key=key):
                self.assertRegex(value, r"^[a-z0-9-]+$")
        (self.root / "studio").mkdir()
        (self.root / "studio/index.html").write_text(
            "const catalog=[['a','A'],['b','B']];\nconst benchmarkReports={\"a\":\"cap-01\"};\n")
        with patch.object(dashboard, "ROOT", self.root), self.assertRaisesRegex(ValueError, "disagree"):
            dashboard.studio_reports()


if __name__ == "__main__":
    unittest.main()
