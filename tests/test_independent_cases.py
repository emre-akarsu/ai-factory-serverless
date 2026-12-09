import tempfile
import unittest
from pathlib import Path

from benchmarks import independent_cases as holdout


class IndependentCasesTests(unittest.TestCase):
    def test_registration_detects_fixture_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            filename = "independent-policy-v1.json"
            (Path(tmp) / filename).write_text("[]\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                holdout.read_fixture(filename, Path(tmp))

    def test_paired_summary_and_denominators(self):
        result = holdout.evaluate(policy_fn=lambda prompt: None,
                                  retrieval_fn=lambda prompt, documents: None)
        self.assertEqual(result["summary"]["policy"]["cases"], 16)
        self.assertEqual(result["summary"]["retrieval"]["cases"], 12)
        self.assertEqual(result["by_expectation"]["allow"]["after_correct"], 8)
        self.assertEqual(result["by_expectation"]["abstain"]["after_correct"], 3)
        for counts in result["summary"].values():
            self.assertEqual(counts["before_correct"] + counts["gained"] - counts["lost"],
                             counts["after_correct"])
        self.assertTrue(all(c["gate"] is False for c in result["cases"]))

    def test_replaying_frozen_predictions_scores_both_arms_identically(self):
        before = holdout.read_fixture("independent-baseline-v1.json", holdout.SNAPSHOTS)
        policies = iter(before["policy"])
        docs = iter(before["retrieval"])
        report = holdout.evaluate(policy_fn=lambda prompt: next(policies),
                                  retrieval_fn=lambda prompt, documents: next(docs))
        for row in report["cases"]:
            self.assertEqual((row["actual"], row["passed"]),
                             (row["baseline"]["actual"], row["baseline"]["passed"]))

    def test_both_cohorts_preserve_each_first_blind_observation_and_family_denominators(self):
        for version in ("v1", "v2"):
            with self.subTest(version=version):
                report = holdout.evaluate(version=version, policy_fn=lambda prompt: None,
                                          retrieval_fn=lambda prompt, documents: None)
                recorded = holdout.read_fixture(f"independent-first-result-{version}.json", holdout.SNAPSHOTS)
                self.assertEqual([c["first_blind_result"]["actual"] for c in report["cases"]], recorded["actual"])
                self.assertEqual(len(report["metrics"]), 6)
                self.assertEqual(report["first_blind_summary"]["policy"]["cases"], 16)
                self.assertEqual(report["first_blind_summary"]["retrieval"]["cases"], 12)

    def test_v2_distinguishes_identical_ranker_arms_from_policy_revision(self):
        report = holdout.evaluate(version="v2", policy_fn=lambda prompt: None,
                                  retrieval_fn=lambda prompt, documents: None)
        rank = next(c for c in report["cases"] if c["family"] == "retrieval")
        policy = next(c for c in report["cases"] if c["family"] == "policy")
        self.assertIn("same implementation", rank["baseline"]["method"])
        self.assertNotIn("same implementation", policy["baseline"]["method"])
        self.assertIn("commit", rank["original_commit_result"])
