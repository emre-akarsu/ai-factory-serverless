import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from client import Client, recovery_review
from factory.engine import Engine


class ClientTests(unittest.TestCase):
    def test_transport_binding(self):
        for bad in ("http://public.example","https://admin@example.com","https://host/?token=bad"):
            with self.assertRaises(ValueError):
                Client(bad,"dummy")
        with self.assertRaises(ValueError):
            Client("https://example.test","secret\n")

    def test_budget_and_completion_require_evidence_for_each_goal(self):
        with TemporaryDirectory() as root:
            engine=Engine(Path(root)/"state.db")
            self.assertEqual(recovery_review(engine,"Atlas","Orion")["status"],"complete")
            self.assertEqual(recovery_review(engine,"Atlas","Orion",max_calls=1)["status"],"budget_exhausted")
            self.assertEqual(recovery_review(engine,"Quasar","Orion")["status"],"needs_review")
            self.assertEqual(recovery_review(engine,"Atlas","Quasar")["status"],"needs_review")
