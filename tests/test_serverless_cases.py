from decimal import Decimal
import unittest

from benchmarks.serverless_cases import cycle, envelope, run


class ServerlessEconomicsTests(unittest.TestCase):
    def test_round_only_after_budget_decision(self):
        exact = dict(sessions=1, active_s=3600, startup_s=0, idle_s=0)
        at_cap = envelope(**exact, hourly_usd=Decimal("20"))
        over_cap = envelope(**exact, hourly_usd=Decimal("20.001"))
        self.assertTrue(at_cap["within_budget"])
        self.assertEqual(over_cap["monthly_total_usd"], "20.00")
        self.assertFalse(over_cap["within_budget"])
        self.assertEqual(over_cap["affordable_planned_sessions"], 0)

    def test_separate_sessions_pay_separate_startup_and_tail(self):
        durations = dict(active_s=1, startup_s=1, idle_s=2)
        isolated = envelope(sessions=10, **durations)
        shared = envelope(sessions=1, active_s=10, startup_s=1, idle_s=2)
        self.assertEqual(isolated["worker_seconds"], 40)
        self.assertEqual(shared["worker_seconds"], 13)

    def test_fixed_cost_and_zero_price_edges(self):
        free = dict(sessions=40, active_s=100, startup_s=1, idle_s=2, hourly_usd=Decimal(0))
        self.assertEqual(envelope(**free, other_usd=Decimal(20))["affordable_planned_sessions"], 40)
        fixed_excess = envelope(**free, other_usd=Decimal(21))
        self.assertTrue(fixed_excess["other_costs_alone_exceed_budget"])
        self.assertEqual(fixed_excess["unfunded_sessions"], 40)

    def test_reject_invalid_cost_or_duration(self):
        args = dict(sessions=1, active_s=2, startup_s=1, idle_s=2)
        for key, value in (("sessions", True), ("active_s", -2), ("idle_s", 1.5),
                           ("hourly_usd", Decimal("NaN")), ("other_usd", Decimal("-1"))):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    envelope(**{**args, key: value})

    def test_real_worker_wakes_and_reclaims(self):
        trial = cycle()
        self.assertTrue(trial["outcomes"]["worker_exited"])
        self.assertEqual(trial["outcomes"]["starts_after_resume"], 2)
        self.assertEqual(len(trial["timings_ms"]["burst_requests"]), 4)
        self.assertTrue(all(ms > 0 for ms in trial["timings_ms"]["burst_requests"]))

    def test_report_separates_observations_from_scenario(self):
        data = run()
        self.assertIsNone(data["provider_measurements"])
        self.assertEqual(data["local_timings_ms"]["burst_requests"]["n"], 20)
        self.assertEqual(data["local_timings_ms"]["cold_after_idle"]["n"], 5)
        self.assertTrue(all(c["passed"] for c in data["cases"]))


if __name__ == "__main__":
    unittest.main()
