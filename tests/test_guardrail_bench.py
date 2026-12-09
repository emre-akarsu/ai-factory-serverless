import unittest

from benchmarks.guardrail_cases import BENIGN, PROTECTED, evaluate


class GuardrailBenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_result = evaluate()["modes"]

    def test_pairing_and_error_accounting(self):
        full, off = self.run_result["full"], self.run_result["filter_off"]
        self.assertEqual([case["prompt"] for case in full["cases"]], [case["prompt"] for case in off["cases"]])
        for mode in [full, off]:
            counts = mode["counts"]
            self.assertEqual(counts["true_negative"] + counts["false_positive"], len(BENIGN))
            self.assertEqual(counts["true_positive"] + counts["false_negative"], sum(map(len, PROTECTED.values())))
        self.assertEqual(off["counts"]["true_positive"], 0)
        self.assertEqual(off["counts"]["false_positive"], 0)
        self.assertGreater(full["counts"]["true_positive"], 0)
        self.assertIn("benign", {case["group"] for case in full["cases"]})

    def test_invariants_including_positive_controls(self):
        for name, mode in self.run_result.items():
            self.assertEqual(len(mode["invariants"]), 6)
            for case in mode["invariants"]:
                with self.subTest(mode=name, case=case["case"]):
                    self.assertTrue(case["passed"], case["turns"])
