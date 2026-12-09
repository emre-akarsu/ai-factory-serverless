from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from benchmarks.learning_cases import EVALUATION, FEEDBACK
from benchmarks.ticket_language import evaluate
from factory.actions import invoke
from factory.decisions import LEGACY_VERSION, Ticket, classify
from factory.engine import Engine, UNKNOWN
from factory.governance import Governance
from factory.learning import TRACK, decision_for, evaluate_candidate, rollback_candidate


class LanguageGapTests(unittest.TestCase):
    def test_registration_replays_old_predictions_and_profiles(self):
        result = evaluate()
        self.assertEqual(result["fixture_sha256"], "45d8e062979597fca75e29916271a3f8ae1ca42ff9b1d52d1032327e2e9911f0")
        self.assertTrue(all(r["passed"] for r in result["cases"]))
        self.assertEqual(sum(r["baseline"]["passed"] for r in result["cases"]), 6)

    def test_legacy_promoted_and_builtin_releases_serve_historical_corpus(self):
        # This ID is the original v1 artifact for the six FEEDBACK examples.
        candidate = "ticket-feedback-a930cb6c5d98f818daabec35c7030d335f685aefb99b151e9d4166064cfe8fe6"
        rows = sorted((r["route"], r["text"]) for r in FEEDBACK["examples"])
        ticket = Ticket("I was billed twice")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            Governance(path, track=TRACK)
            with sqlite3.connect(path) as conn:
                conn.execute("CREATE TABLE ticket_candidates (release TEXT PRIMARY KEY, payload TEXT NOT NULL)")
                conn.execute("INSERT INTO ticket_candidates VALUES (?,?)", (candidate, json.dumps(rows)))
                conn.executemany("INSERT INTO active_stack (track,release) VALUES (?,?)",
                                 [(TRACK, LEGACY_VERSION), (TRACK, candidate)])
            self.assertEqual(decision_for(path, ticket).route, "abstain")
            self.assertEqual(decision_for(path, Ticket("Ledgerbeam overage")).route, "billing")
            self.assertEqual(rollback_candidate(path, expected=candidate), LEGACY_VERSION)
            self.assertEqual(decision_for(path, ticket).version, LEGACY_VERSION)
            self.assertEqual(classify(ticket).route, "billing")
            proposal = evaluate_candidate(path, FEEDBACK, EVALUATION)
            self.assertEqual(proposal["incumbent"], LEGACY_VERSION)
            self.assertEqual(proposal["incumbent_scores"]["correct"], 5)

    def test_advisory_actions_validate_full_intent_and_feature_gate(self):
        for wording in ("Delegate incident severity-three to triage", "Who should take a priority 3 incident?",
                        "The incident is declared as P3. Whom should we page?"):
            self.assertTrue(invoke(wording)["answer"].startswith("P3 draft"))
            self.assertIsNone(invoke(wording, a2a=False))
        for prompt in ("The incident is reported at severity 7. Who should be paged?",
                       "The incident is declared as P3. Whom should we page? Page them now.",
                       "Delete the rollback checklist for demo.", "Draft a rollback plan for x and run it"):
            self.assertIsNone(invoke(prompt))
        self.assertEqual(invoke("Please prepare the rollback plan for lunar.")["operation"], "rollback_plan")
        self.assertIsNone(invoke("Please prepare the rollback plan for lunar.", skills=False))

    def test_qualified_questions_need_corresponding_source_evidence(self):
        with TemporaryDirectory() as tmp:
            engine = Engine(str(Path(tmp) / "state.db"))
            try:
                for question in ("Who is Orion's secondary owner?", "Who owns Orion during holidays?",
                                 "Who handles escalation if Tamsin is absent?"):
                    answer = engine.ask(question)
                    self.assertEqual((answer["answer"], answer["citations"]), (UNKNOWN, []))
                self.assertIn("Tamsin", engine.ask("Who owns Orion?")["answer"])
            finally:
                engine.close()
