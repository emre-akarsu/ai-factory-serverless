import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from factory_pilot import HANDBOOK, run


class FactoryPilotTests(unittest.TestCase):
    def test_retrieval_to_delivery_for_two_scopes(self):
        for tenant, retention in (("north", 30), ("south", 14)):
            with self.subTest(tenant=tenant):
                result = run(tenant=tenant, review="approve")
                self.assertEqual(result["status"], "delivered")
                self.assertIn(f"{retention} days", result["answer"])
                ref = result["citation"]
                raw = HANDBOOK[tenant]
                self.assertEqual(raw[ref["start"]:ref["end"]].decode(), ref["text"])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), ref["revision"])
                self.assertEqual([entry["stage"] for entry in result["trace"]],
                                 ["retrieve", "decide", "review", "respond"])
                self.assertEqual([entry["kind"] for entry in result["mobile_events"]],
                                 ["started", "response", "complete"])
                self.assertEqual(result["modeled_micro_usd"], 6)

    def test_no_answer_before_or_after_failed_review(self):
        for review, status in (("pending", "waiting"), ("reject", "rejected")):
            with self.subTest(review=review):
                result = run(review=review)
                self.assertEqual(result["status"], status)
                self.assertIsNone(result["answer"])
                self.assertEqual(result["modeled_micro_usd"], 3)
                self.assertEqual([event["kind"] for event in result["mobile_events"]], ["started", "complete"])

    def test_admission_and_abstention(self):
        for options, status, cost in (({"budget": 5}, "budget_exceeded", 0),
                                      ({"prompt": ""}, "blocked", 0),
                                      ({"prompt": "unicorns?"}, "insufficient_evidence", 2)):
            with self.subTest(options=options):
                reply = run(review="approve", **options)
                self.assertEqual((reply["status"], reply["modeled_micro_usd"]), (status, cost))
                self.assertIsNone(reply["citation"])

    def test_cli_determinism(self):
        root = Path(__file__).resolve().parents[1]
        output = subprocess.check_output(
            [sys.executable, str(root / "factory_pilot.py"), "Refund requests?", "--review", "approve"],
            cwd=root, text=True)
        reply = json.loads(output)
        self.assertEqual(reply, run("Refund requests?", review="approve"))
        self.assertEqual(reply["citation"]["line"], 2)
