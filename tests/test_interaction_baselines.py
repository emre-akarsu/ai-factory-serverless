import json
import unittest

from benchmarks.cap_interaction import run


class InteractionBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panels = run()

    def test_each_inventory_row_has_an_executed_labeled_comparison(self):
        self.assertEqual([panel["id"] for panel in self.panels], list(range(15, 27)))
        json.dumps(self.panels, allow_nan=False)
        for panel in self.panels:
            with self.subTest(capability=panel["id"]):
                cases = [case for case in panel["cases"] if "baseline" in case]
                self.assertGreaterEqual(len(cases), 1)
                for case in cases:
                    baseline = case["baseline"]
                    self.assertTrue(case["passed"], case)
                    self.assertTrue(baseline["method"].strip())
                    self.assertIs(baseline["passed"], baseline["actual"] == case["expected"])
                    self.assertGreaterEqual(baseline["elapsed_ms"], 0)

    def test_controls_keep_real_parity_and_actual_trial_outputs(self):
        by_id = {panel["id"]: [case["baseline"] for case in panel["cases"] if "baseline" in case]
                 for panel in self.panels}
        equal_outcomes = {identifier for identifier, trials in by_id.items()
                          if any(trial["passed"] for trial in trials)}
        self.assertEqual(equal_outcomes, {17, 22, 25})
        self.assertEqual(by_id[16][0]["actual"], -32601)
        self.assertEqual(by_id[23][0]["actual"], "previewed")
        self.assertEqual(by_id[24][0]["actual"], 20)
        self.assertEqual(by_id[26][0]["actual"], "simulated_receipt")
