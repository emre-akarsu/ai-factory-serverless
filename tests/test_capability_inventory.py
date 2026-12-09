import unittest

from benchmarks.capabilities import assemble


class InventoryContracts(unittest.TestCase):
    def setUp(self):
        self.catalog = {1: {"capability": "Retrieval", "family": "Knowledge"}}
        self.case = {
            "name": "Ask", "input": "Who owns Orion?", "expected": "Tamsin", "actual": None,
            "passed": False, "gate": False, "baseline": {"actual": None, "passed": False},
        }
        self.panel = {
            "id": 1, "method": "Retrieve", "limitations": "Fixture", "implementation": "runtime",
            "cases": [self.case],
        }

    def assemble(self):
        return assemble([("knowledge", [self.panel], 0.5)], self.catalog)

    def test_retains_observed_failure(self):
        report = self.assemble()["reports"][0]
        self.assertEqual(report["title"], "Retrieval")
        self.assertFalse(report["cases"][0]["passed"])

    def test_requires_executed_baseline_for_each_inventory_report(self):
        del self.case["baseline"]
        with self.assertRaisesRegex(ValueError, "Missing paired"):
            self.assemble()

    def test_rejects_nonboolean_comparison_status(self):
        self.case["baseline"]["passed"] = "no"
        with self.assertRaisesRegex(ValueError, "Invalid comparison"):
            self.assemble()
