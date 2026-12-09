import unittest

from benchmarks.decision_cases import CASES, evaluate
from factory.actions import invoke
from factory.decisions import MODEL_VERSION, TRAINING, Ticket, classify, literal_baseline


class DecisionTests(unittest.TestCase):
    def test_typed_input_and_version(self):
        for invalid in ("", " ", None, "x" * 4097):
            with self.assertRaises(ValueError):
                Ticket(invalid)
        with self.assertRaises(TypeError):
            classify("raw text")
        self.assertEqual(classify(Ticket("refund duplicate charge")).version, MODEL_VERSION)

    def test_response_schema(self):
        sample = classify(Ticket("My invoice has a duplicate charge"))
        self.assertEqual(sample.route, "billing")
        self.assertGreaterEqual(sample.score, 0)
        self.assertLessEqual(sample.score, 1)
        self.assertIn("invoice", sample.evidence)

    def test_abstain_on_out_of_vocab(self):
        self.assertEqual(classify(Ticket("mountain hiking weather")).route, "abstain")

    def test_repetition_cannot_amplify_evidence(self):
        a = classify(Ticket("retention"))
        b = classify(Ticket("retention " * 20))
        self.assertEqual(a, b)

    def test_literal_baseline_ambiguity(self):
        self.assertEqual(literal_baseline(Ticket("privacy or billing")), "abstain")
        self.assertEqual(literal_baseline(Ticket("go to privacy")), "privacy")

    def test_train_test_isolation_and_metrics(self):
        training = {s.casefold() for docs in TRAINING.values() for s in docs}
        held_out = {prompt.casefold() for _, prompt in CASES}
        self.assertFalse(training & held_out)
        self.assertEqual(len(held_out), len(CASES))
        report = evaluate()
        self.assertEqual(report["trained"]["total"], len(CASES))
        self.assertGreater(report["trained"]["correct"], report["literal"]["correct"])

    def test_action_decision_ablation(self):
        prompt = "Classify ticket: My invoice has a duplicate charge"
        self.assertEqual(invoke(prompt)["answer"], "billing")
        self.assertEqual(invoke(prompt)["component"], "decision")
        self.assertIsNone(invoke(prompt, decision=False))
        self.assertIsNone(invoke("Classify ticket: "))


if __name__ == "__main__":
    unittest.main()
