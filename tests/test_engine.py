import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from factory.engine import Engine, Features, from_manifest


class EngineIntegration(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "state.sqlite"
        self.engine = Engine(self.db)
        self.addCleanup(self.engine.close)

    def test_revisions_scope_and_erasure(self):
        ask = self.engine.ask
        q = "When can I get my money back?"
        ask("Add document redleaf: Reimbursement takes seven business days.")
        self.assertEqual(ask(q)["citations"], ["private:redleaf"])
        self.assertTrue(ask(q)["cached"])
        self.assertNotIn("seven", ask(q, tenant="other")["answer"])
        ask("Add document redleaf: Reimbursement takes fifteen days.")
        self.assertIn("fifteen", ask(q)["answer"])
        ask("Remove document redleaf")
        self.assertNotIn("fifteen", ask(q)["answer"])
        self.engine.forget(tenant="demo", app="ops", user="tester")
        self.assertFalse(ask(q)["cached"])

    def test_verification_and_date_abstention(self):
        q = "What is the Comet retention period?"
        self.assertIn("needs-review", self.engine.ask(q)["trace"])
        self.assertIn("30 days", self.engine.ask(q, features=replace(Features(), loop=False))["answer"])
        self.assertEqual(self.engine.ask("On what date does the Atlas recovery window expire?")["citations"], [])

    def test_graph_and_profile_isolation(self):
        q = "Who owns Orion?"
        result = self.engine.ask(q)
        self.assertIn("Tamsin", result["answer"])
        self.assertEqual(result["citations"], ["tamsin","orion"])
        self.assertEqual(self.engine.ask(q, features=replace(Features(), graph=False))["citations"], [])

    def test_bound_memory(self):
        self.engine.ask("Please keep Oslo as my region.")
        self.assertIn("Oslo", self.engine.ask("Which region did I ask you to remember?")["answer"])
        self.assertNotIn("Oslo", self.engine.ask("What is my region?", app="other")["answer"])
        self.engine.ask("Remember my region is Riga")
        self.assertIn("Riga",self.engine.ask("What is my region?")["answer"])

    def test_deny_policy_overrides_in_trusted_app_manifest(self):
        p = Path(self.folder.name)/"profile.json"
        for bad in ({"guardrails":False},{"graph":"off"},{"invalid":True}):
            p.write_text(json.dumps({"features":bad}))
            with self.assertRaises(ValueError):
                from_manifest(p)
        p.write_text('{"features":{"mcp":false}}')
        self.assertFalse(from_manifest(p).mcp)

    def test_bad_inputs_and_unknown(self):
        for bad in (None, " ", "x"*2001):
            with self.assertRaises(ValueError):
                self.engine.ask(bad)
        with self.assertRaises(ValueError):
            self.engine.ask("valid",tenant="")
        self.assertEqual(self.engine.ask("What is the Atlas password?")["citations"], [])
