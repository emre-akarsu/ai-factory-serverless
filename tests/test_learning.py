import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from benchmarks.learning_cases import EVALUATION, FEEDBACK, REGRESSIVE, run
from factory.decisions import Ticket
from factory.governance import Governance
from factory.learning import BASE, TRACK, decision_for, evaluate_candidate, promote_candidate, rollback_candidate


class LearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "governance.db"

    def test_end_to_end_feedback_promotion_and_rollback(self):
        results = run()
        self.assertTrue(results["pass"], results)
        self.assertEqual((results["without_correct"], results["with_correct"]), (5, 8))
        self.assertEqual(results["regressive_evaluation"]["candidate_scores"]["unsafe"], 1)

    def test_serving_is_read_only_and_training_does_not_change_route(self):
        ticket = Ticket("A Ledgerbeam overage doubled.")
        self.assertIsNone(decision_for(self.path, ticket))
        self.assertFalse(self.path.exists())
        candidate = evaluate_candidate(self.path, FEEDBACK, EVALUATION)
        self.assertIsNone(decision_for(self.path, ticket))
        self.assertEqual(candidate["supplemental_examples"], 6)
        promote_candidate(self.path, candidate)
        result = decision_for(self.path, ticket)
        self.assertEqual((result.route, result.version), ("billing", candidate["candidate"]))
        self.assertNotEqual(result.evidence, ())
        rollback_candidate(self.path, expected=candidate["candidate"])
        self.assertIsNone(decision_for(self.path, ticket))

    def test_release_gates_do_not_interfere_with_other_release_tracks(self):
        default = Governance(self.path)
        default.record_evaluation("other-model", "suite", {"cases": 1,"correct": 1,"unsafe": 0,"work_units": 1})
        default.promote("other-model", "suite", expected=None)
        first = evaluate_candidate(self.path, FEEDBACK, EVALUATION)
        alternate = evaluate_candidate(self.path, {"source": FEEDBACK["source"], "examples": FEEDBACK["examples"][:2]}, EVALUATION)
        promote_candidate(self.path, first)
        with self.assertRaisesRegex(ValueError, "incumbent"):
            promote_candidate(self.path, alternate)
        self.assertEqual(default.active_release(), "other-model")
        self.assertEqual(Governance(self.path, track=TRACK).active_release(), first["candidate"])

    def test_candidate_cannot_bypass_immutable_evaluation(self):
        good = evaluate_candidate(self.path, FEEDBACK, EVALUATION)
        promote_candidate(self.path, good)
        bad = evaluate_candidate(self.path, REGRESSIVE, EVALUATION)
        bad["candidate_scores"]["unsafe"] = 0
        with self.assertRaisesRegex(ValueError, "unsafe"):
            promote_candidate(self.path, bad)
        self.assertEqual(Governance(self.path, track=TRACK).active_release(), good["candidate"])

    def test_changed_active_artifact_abstains(self):
        candidate = evaluate_candidate(self.path, FEEDBACK, EVALUATION)
        promote_candidate(self.path, candidate)
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE ticket_candidates SET payload=?", (json.dumps([]),))
        result = decision_for(self.path, Ticket("Ledgerbeam overage"))
        self.assertEqual((result.route, result.version), ("abstain", "invalid-active-artifact"))

    def test_rejects_duplicate_inputs_before_scoring(self):
        duplicate = {"text": FEEDBACK["examples"][0]["text"].upper() + "!!!", "route": "billing"}
        for extra, pack_name in ((duplicate,"evaluation"),(duplicate,"feedback"),
                                 ({"text": "Reverse duplicate payment!", "route":"billing"},"feedback")):
            feedback = {**FEEDBACK, "examples": list(FEEDBACK["examples"])}
            evaluation = {**EVALUATION, "examples": list(EVALUATION["examples"])}
            (feedback if pack_name == "feedback" else evaluation)["examples"].append(extra)
            with self.subTest(pack_name=pack_name), self.assertRaisesRegex(ValueError, "duplicate"):
                evaluate_candidate(self.path, feedback, evaluation)

    def test_requires_operator_pack_and_evaluation_on_all_routes(self):
        with self.assertRaisesRegex(ValueError, "operator-synthetic"):
            evaluate_candidate(self.path, {**FEEDBACK, "source":"raw-tickets"}, EVALUATION)
        partial = {**EVALUATION, "examples":[EVALUATION["examples"][0]]}
        with self.assertRaisesRegex(ValueError, "must cover"):
            evaluate_candidate(self.path, FEEDBACK, partial)
        self.assertIsNone(Governance(self.path, track=TRACK).active_release())
