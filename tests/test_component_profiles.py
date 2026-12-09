import unittest
from unittest.mock import patch

from benchmarks.component_profiles import collect, cost_scenario, summarize
from benchmarks.profile_meter import finish_panel, recording


class ComponentProfiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profiles = collect(1)["profiles"]

    def test_all_component_measurements_have_their_own_boundary(self):
        self.assertEqual(set(self.profiles), {str(n) for n in range(1, 60)})
        for profile in self.profiles.values():
            with self.subTest(profile=profile["id"]):
                self.assertGreater(profile["timing"]["wall_ms_median"], 0)
                self.assertEqual(len(profile["timing"]["cpu_ms_samples"]), 1)
                self.assertGreater(profile["cases"]["paired"], 0)
                self.assertLessEqual(profile["cases"]["paired"], profile["cases"]["total"])
                self.assertEqual(profile["resources"]["hosted_provider_usd"], 0)
                self.assertIsNone(profile["resources"]["local_cost_usd"])

    def test_timed_callbacks_and_eager_outputs_remain_distinct(self):
        for identifier in ("1", "15", "49"):
            pairs = self.profiles[identifier]["paired_timings"]
            self.assertTrue(pairs)
            self.assertEqual(len(pairs[0]["enabled_ms_samples"]), 1)
            self.assertGreaterEqual(pairs[0]["baseline_ms_median"], 0)
        self.assertEqual(self.profiles["44"]["paired_timings"], [])

    def test_local_token_provenance_excludes_accounting_and_non_model_code(self):
        token = self.profiles["39"]["resources"]["local_model_tokens"][0]
        self.assertEqual((token["input"], token["output"]), (120, 960))
        for identifier in ("16", "38", "59"):
            self.assertEqual(self.profiles[identifier]["resources"]["local_model_tokens"], [])
        self.assertEqual(self.profiles["39"]["resources"]["hosted_output_tokens"], 0)

    def test_timing_windows_exclude_preceding_panel_and_reset(self):
        with patch("benchmarks.profile_meter.perf_counter_ns", side_effect=[0, 5_000_000, 7_000_000]), \
             patch("benchmarks.profile_meter.process_time_ns", side_effect=[0, 1_000_000, 1_500_000]):
            with recording() as meter:
                finish_panel(1)
                finish_panel(2)
        self.assertEqual(meter.windows, {1: (5.0, 1.0), 2: (2.0, 0.5)})
        finish_panel(3)
        self.assertNotIn(3, meter.windows)

    def test_optional_cost_scenario_scales_exclusive_time(self):
        profile = {"timing": {"wall_ms_median": 1800000}}
        self.assertEqual(cost_scenario(profile, 0.20)["estimated_usd"], 0.10)
        self.assertIsNone(cost_scenario(profile, None))
        with self.assertRaises(ValueError):
            cost_scenario(profile, float("nan"))

    def test_repetitions_cannot_change_scoring_silently(self):
        rows = [{"id": 1, "cases": [{"name": "normal", "passed": passed}]} for passed in (True, False)]
        with self.assertRaisesRegex(ValueError, "Nonrepeatable"):
            summarize(rows, [(1, 1), (2, 2)], [[], []])
