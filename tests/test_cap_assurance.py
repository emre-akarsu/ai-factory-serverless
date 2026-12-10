import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import dataops
from benchmarks.cap_assurance import run
from factory.governance import Governance
from factory.web import Principal
from lab_assurance import AssuranceBook, sign_release, verify_release


class AssuranceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book = AssuranceBook(self.root / "authority.db")
        self.owner = Principal("studio", "app", "owner", "operator")
        self.book.bootstrap("studio", "app", "owner")
        for name in ("a", "b"):
            self.book.enroll(self.owner, name)

    def test_one_owner_transfer_wins_concurrent_requests(self):
        def transfer(name):
            try:
                self.book.transfer(self.owner, name, 1)
            except (PermissionError, ValueError):
                return None
            return name

        with ThreadPoolExecutor(2) as pool:
            winners = [name for name in pool.map(transfer, ["a", "b"]) if name]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.book.owner(self.owner), winners[0])

    def test_grant_cannot_revive_after_offboard_and_reenroll(self):
        actor = Principal("studio", "app", "a", "viewer")
        grant = self.book.delegate(self.owner, "a", "svc", "read", "doc", 20, 1_900_000_000)
        def allowed():
            return self.book.authorized(actor, grant, "svc", "read", "doc", 1_900_000_001)
        self.assertTrue(allowed())
        self.book.offboard(self.owner, "a")
        self.assertFalse(allowed())
        self.book.enroll(self.owner, "a")
        self.assertFalse(allowed())

    def test_concurrent_identical_meter_replay_is_charged_once(self):
        def record(_):
            return self.book.meter(self.owner, "event", None, "decide", 9, 7)
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(record, range(12))), [63] * 12)
        self.assertEqual(self.book.total(self.owner), 63)
        with self.assertRaises(ValueError):
            self.book.meter(self.owner, "event", None, "respond", 9, 7)

    def test_independent_appeal_review_survives_ownership_change(self):
        self.book.appeal(self.owner, "self", "wrong time zone")
        with self.assertRaises(PermissionError):
            self.book.correct(self.owner, "self", "Europe/London")
        self.book.transfer(self.owner, "b", 1)
        new_owner = Principal("studio", "app", "b", "operator")
        result = self.book.correct(new_owner, "self", "Europe/London")
        self.assertEqual(result, self.book.view(self.owner, "self")["receipt"])
        self.assertEqual(self.book.correct(new_owner, "self", "Europe/London"), result)

    def test_retry_interrupted_erasure_finishes_and_preserves_closure(self):
        db = self.root / "app.db"
        store, _ = dataops.initialize(db)
        ledger = Governance(dataops.governance_path(db))
        store.put_memory("studio", "app", "a", "tz", "UTC")
        interrupted = Mock()
        interrupted.erase_subject.side_effect = OSError("simulated interrupted store cleanup")
        with self.assertRaises(OSError):
            self.book.retire(self.owner, "a", interrupted, store)
        with self.assertRaises(ValueError):
            self.book.enroll(self.owner, "a")
        self.assertEqual(store.get_memory("studio", "app", "a", "tz"), "UTC")
        self.book.retire(self.owner, "a", ledger, store)
        self.assertIsNone(store.get_memory("studio", "app", "a", "tz"))
        self.assertFalse(ledger.allow_request("studio", "app", "a", limit=1, window_seconds=10))

    def test_manifest_verification_uses_canonical_order_and_secret(self):
        artifacts = {"a": b"1", "b": b"2"}
        key = bytes(range(32))
        signature = sign_release(key, "studio", artifacts)
        self.assertTrue(verify_release(key, "studio", {"b": b"2", "a": b"1"}, signature))
        self.assertFalse(verify_release(bytes(reversed(key)), "studio", artifacts, signature))

    def test_benchmark_records_all_measured_observations(self):
        reports = json.loads(json.dumps(run()))
        self.assertEqual([row["id"] for row in reports], list(range(49, 59)))
        for row in reports:
            self.assertTrue(row["method"] and row["limitations"] and row["implementation"])
            self.assertGreaterEqual(len(row["cases"]), 2)
            self.assertTrue(any("baseline" in case for case in row["cases"]))
            for case in row["cases"]:
                with self.subTest(component=row["id"], case=case["name"]):
                    self.assertTrue(case["passed"])
                    self.assertEqual(case["actual"], case["expected"])
                    self.assertGreaterEqual(case["latency_ms"], 0)
