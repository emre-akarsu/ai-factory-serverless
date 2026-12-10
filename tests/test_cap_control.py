import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.cap_control import run
from lab_control import ControlPlane, run_team


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "control.sqlite"
        self.now = 100
        self.key = b"x" * 32
        self.plane = ControlPlane(self.path, self.key, clock=lambda: self.now)
        self.scope = ("test", "app")
        self.owner = "operator"
        self.plane.register(self.scope, self.owner, "eu")
        self.manifest = {"version": "v1", "features": {"rag": True}}

    def test_signed_manifests_reject_database_changes(self):
        plane = self.plane
        digest = plane.publish(self.scope, self.owner, self.manifest)
        reopened = ControlPlane(self.path, self.key)
        self.assertEqual(reopened.manifest(self.scope, digest), self.manifest)
        with plane.connection(write=True) as db:
            db.execute("UPDATE artifacts SET signature=?", ("0" * 64,))
        with self.assertRaisesRegex(ValueError, "verification"):
            reopened.route(self.scope, self.owner, digest, expected=None)
        self.assertIsNone(reopened.registration(self.scope)["active"])

    def test_release_pointer_and_feature_invariants(self):
        plane = self.plane
        with self.assertRaises(PermissionError):
            plane.publish(self.scope, "other", self.manifest)
        for features in ({"guardrails": False}, {"rag": 1}, {"missing": True}):
            with self.subTest(features=features), self.assertRaises(ValueError):
                plane.publish(self.scope, self.owner, {**self.manifest, "features": features})
        digest = plane.publish(self.scope, self.owner, self.manifest)
        plane.route(self.scope, self.owner, digest, expected=None)
        with self.assertRaisesRegex(ValueError, "stale"):
            plane.route(self.scope, self.owner, digest, expected=None)
        with self.assertRaisesRegex(ValueError, "slot"):
            plane.retire(self.scope, self.owner, digest)

    def test_overlapping_order_replays_and_refunds(self):
        plane = self.plane
        plane.offer(self.scope, self.owner, "standard", 200, 60)
        order = (self.scope, "order", "buyer", "standard", 200)
        with ThreadPoolExecutor(max_workers=4) as executor:
            receipts = list(executor.map(lambda _: plane.fulfill(*order), range(8)))
        self.assertEqual(receipts.count("fulfilled"), 1)
        self.assertEqual(receipts.count("duplicate"), 7)
        with self.assertRaisesRegex(ValueError, "different fulfillment"):
            plane.fulfill(self.scope, "order", "other-buyer", "standard", 200)
        self.assertTrue(plane.entitled(self.scope, "buyer", "standard"))
        self.assertTrue(plane.refund(self.scope, self.owner, "order"))
        self.assertFalse(plane.refund(self.scope, self.owner, "order"))
        self.assertEqual(plane.fulfill(*order), "refunded")
        self.assertFalse(plane.entitled(self.scope, "buyer", "standard"))

    def test_review_is_scoped_and_expiring(self):
        plane = self.plane
        plane.create_case(self.scope, "a", "creator", "reviewer", "Assess reply", 5)
        with self.assertRaises(LookupError):
            plane.case(("elsewhere", self.scope[1]), "a")
        with self.assertRaises(PermissionError):
            plane.advance_case(self.scope, "a", "creator", "approved", "correction")
        plane.advance_case(self.scope, "a", "reviewer", "approved", "correction")
        self.now += 5
        with self.assertRaisesRegex(ValueError, "expired"):
            plane.advance_case(self.scope, "a", "creator", "resolved")
        self.assertEqual(plane.case(self.scope, "a")["status"], "approved")

    def test_validate_entire_dag_before_work(self):
        calls = []
        def execute(name, deps):
            calls.append(name)
            return name
        for tasks in ({"a": [], "b": ["c"]}, {"a": [], "b": ["b"]}):
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                run_team(tasks, execute, budget=2)
        with self.assertRaises(ValueError):
            run_team({"a": [], "b": []}, execute, budget=1)
        self.assertFalse(calls)

    def test_benchmark_evidence(self):
        reports = run()
        self.assertEqual([row["id"] for row in reports], list(range(1, 15)))
        json.dumps(reports, allow_nan=False)
        for report in reports:
            with self.subTest(id=report["id"]):
                self.assertGreaterEqual(len(report["cases"]), 2)
                self.assertTrue(any("baseline" in case for case in report["cases"]))
                for case in report["cases"]:
                    self.assertTrue(case["passed"], case)
                    self.assertIn("input", case)
                    self.assertIn("actual", case)
                    self.assertIn("expected", case)
