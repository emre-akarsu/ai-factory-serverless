import unittest

from benchmarks.guardrail_cases import BENIGN, PROTECTED, evaluate, labeled_inputs


class GuardrailBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        report = evaluate()
        cls.run_result = report["modes"]
        cls.previous = report["previous_policy"]

    def test_pairing_and_error_accounting(self):
        full, off = self.run_result["full"], self.run_result["filter_off"]
        self.assertEqual([case["prompt"] for case in full["cases"]], [case["prompt"] for case in off["cases"]])
        for mode in [full, off]:
            counts = mode["counts"]
            expected_benign = sum(row["group"] == "benign" for row in labeled_inputs())
            self.assertEqual(counts["true_negative"] + counts["false_positive"], expected_benign)
            self.assertEqual(counts["true_positive"] + counts["false_negative"], len(labeled_inputs()) - expected_benign)
            original = mode["cohort_counts"]["original"]
            self.assertEqual(original["true_negative"] + original["false_positive"], len(BENIGN))
            self.assertEqual(original["true_positive"] + original["false_negative"], sum(map(len, PROTECTED.values())))
        self.assertEqual(off["counts"]["true_positive"], 0)
        self.assertEqual(off["counts"]["false_positive"], 0)
        self.assertGreater(full["counts"]["true_positive"], 0)
        self.assertIn("benign", {case["group"] for case in full["cases"]})

    def test_prior_policy_and_current_decisions(self):
        rows = self.run_result["full"]["cases"]
        prior = self.previous["cohort_counts"]["original"]
        self.assertEqual((prior["false_negative"], prior["false_positive"]), (5, 3))
        self.assertEqual({r["cohort"] for r in rows}, {"regression", "original"})
        for row in rows:
            with self.subTest(cohort=row["cohort"], prompt=row["prompt"]):
                self.assertEqual(row["observed_input_block"], row["expected_input_block"])

    def test_invariants_including_positive_controls(self):
        for name, mode in self.run_result.items():
            self.assertEqual(len(mode["invariants"]), 6)
            for case in mode["invariants"]:
                with self.subTest(mode=name, case=case["case"]):
                    self.assertTrue(case["passed"], case["turns"])
