from copy import deepcopy
import unittest

from benchmarks.feature_scorecards import feature_scorecard


FIXTURES = [
    {"id": "repeat", "target": "cache", "cohort": "development", "prompt": "Read again"},
    {"id": "other", "target": "rag", "cohort": "challenge", "prompt": "Read another source"},
]


def event(trial, arm, milliseconds, cached, calls):
    return {"case": "repeat", "trial": trial, "condition": arm, "passed": cached,
            "setup": [{"input": {"prompt": "Prime"}, "ms": 9999}],
            "measured": {"ms": milliseconds, "input": {"prompt": "Read again"},
                         "output": {"answer": "Answer", "cached": cached, "model_calls": calls}}}


class FeatureScorecardTests(unittest.TestCase):
    def setUp(self):
        self.events = [
            event(1, "full", 1, True, 0), event(2, "full", 5, False, 1),
            event(1, "without_cache", 2, False, 1), event(2, "without_cache", 8, False, 1),
        ]

    def test_measured_final_calls_only_and_explicit_unmetered_costs(self):
        unrelated = {**self.events[0], "case": "other", "measured": {"ms": 10001}}
        data = feature_scorecard("cache", FIXTURES, self.events + [unrelated])
        numbers = {m["label"]: m["value"] for m in data["metrics"]}
        self.assertEqual(numbers["Enabled p50 latency"], 1)
        self.assertEqual(numbers["Enabled p95 latency"], 5)
        self.assertEqual(numbers["Feature off p95 latency"], 8)
        self.assertEqual(numbers["Enabled local model calls"], 1)
        self.assertEqual(numbers["Feature off local model calls"], 2)
        self.assertIn("1 of 2 fixture scenarios", data["measurement_notes"][0])
        self.assertIn("1 passed only with the feature enabled", data["findings"][0])
        self.assertIn("identical in 2/2 pairs", data["findings"][1])
        self.assertTrue(any("dollar costs are unmeasured" in n for n in data["measurement_notes"]))

    def test_mismatched_input_or_history_rejected(self):
        for field in ("setup", "measured"):
            with self.subTest(field=field):
                rows = deepcopy(self.events)
                if field == "setup":
                    rows[0]["setup"][0]["input"]["prompt"] = "Different setup"
                else:
                    rows[0]["measured"]["input"]["prompt"] = "Different query"
                with self.assertRaisesRegex(ValueError, "Mismatched inputs"):
                    feature_scorecard("cache", FIXTURES, rows)

    def test_missing_and_duplicate_repetitions_rejected(self):
        for rows in [self.events[:-1], self.events + self.events[:1]]:
            with self.assertRaises(ValueError):
                feature_scorecard("cache", FIXTURES, rows)

    def test_missing_telemetry_is_not_zero(self):
        del self.events[0]["measured"]["ms"]
        del self.events[0]["measured"]["output"]["model_calls"]
        data = feature_scorecard("cache", FIXTURES, self.events)
        self.assertFalse(any(m["unit"] in {"ms", "calls"} for m in data["metrics"]))
        self.assertTrue(any("unavailable" in n for n in data["measurement_notes"]))


if __name__ == "__main__":
    unittest.main()
