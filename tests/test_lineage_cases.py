import json
import unittest

from benchmarks.lineage_cases import NORTH, SOUTH, SHEETS, D, O, setup, run


class LineageTests(unittest.TestCase):
    def test_utf8_byte_range_survives_wire_round_trip(self):
        graph, _ = setup()
        observed = graph.query(NORTH, "Who maintains the dependency of Aurora?", "Aurora", [D, O])
        self.assertEqual(observed["answer"], "Léa")
        first, second = [hop["citation"] for hop in json.loads(json.dumps(observed["path"]))]
        self.assertNotEqual(first["start"], SHEETS["deploy-017"].index(first["quote"]))
        self.assertEqual(graph.resolve(NORTH, first), b"Aurora depends on Atlas.")
        self.assertEqual(graph.resolve(NORTH, second), "Atlas is maintained by Léa.".encode())
        for invalid in (dict(first, scope="north"), dict(first, document=[]),
                        dict(first, start=True), dict(first, revision="0" * 64)):
            self.assertIsNone(graph.resolve(NORTH, invalid))
        self.assertIsNone(graph.resolve(SOUTH, first))  # Includes the same bytes under the same document ID.

    def test_replacement_and_failed_write(self):
        graph, _ = setup()
        cite = graph.query(NORTH, "", "Aurora", [D])["path"][0]["citation"]
        with self.assertRaises(UnicodeDecodeError):
            graph.put(NORTH, cite["document"], b"bad\xff")
        self.assertIsNotNone(graph.resolve(NORTH, cite))
        graph.put(NORTH, cite["document"], b"Reissued\nAurora depends on Atlas.\n")
        self.assertIsNone(graph.resolve(NORTH, cite))
        self.assertTrue(graph.delete(NORTH, cite["document"]))
        self.assertEqual(graph.query(NORTH, "", "Aurora", [D])["status"], "no_evidence")
        self.assertEqual(graph.query(SOUTH, "", "Aurora", [D])["answer"], "Atlas")

    def test_paths_are_bounded_and_facts_exclude_free_form_notes(self):
        graph, _ = setup()
        graph.put(NORTH, "note", b"Opinion: Aurora probably depends on Zeta.\n")
        self.assertEqual(graph.query(NORTH, "", "Aurora", [D])["answer"], "Atlas")
        for invalid in ([], [D]*5, [("free-form", "out")], [("owner", "upstream")]):
            with self.assertRaises(ValueError):
                graph.query(NORTH, "", "Aurora", invalid)

    def test_conflict_exposes_both_verifiable_witnesses(self):
        graph, _ = setup(("second", "Atlas is maintained by Mara.\n"))
        observation = graph.query(NORTH, "", "Atlas", [O])
        self.assertEqual(observation["status"], "conflict")
        self.assertIsNone(observation["answer"])
        witnesses = observation["blocking_evidence"]
        self.assertEqual({e["to"] for e in witnesses}, {"Mara", "Léa"})
        for witness in witnesses:
            self.assertIsNotNone(graph.resolve(NORTH, witness["citation"]))

    def test_report_keeps_valid_alternative_proofs_and_cost_boundary(self):
        result = run(3)
        rows = {c["name"]:c for c in result["cases"]}
        self.assertEqual(len(rows), 27)
        self.assertTrue(all(c["passed"] for c in rows.values()))
        self.assertTrue(rows["duplicate-support"]["baseline"]["passed"])
        self.assertIn(rows["duplicate-support"]["baseline"]["actual"],
                      [rows["duplicate-support"]["expected"], *rows["duplicate-support"]["acceptable_alternatives"]])
        self.assertTrue(rows["reverse"]["baseline"]["passed"])
        self.assertFalse(rows["three-hop"]["baseline"]["passed"])
        self.assertIsNone(result["usage"]["observed_provider_bill"])
        self.assertEqual(result["usage"]["generative_model_calls"], 0)
        self.assertEqual(len(rows["direct"]["baseline"]["latency_ms"]), 3)
        self.assertEqual({r["label"]:r["value"] for r in result["metrics"]}["Timed queries across all arms"], 132)


    def test_column_jobs_bind_live_bytes_and_ignore_unread_fields_for_impact(self):
        from factory.lineage import ColumnLedger

        ledger = ColumnLedger()
        ledger.publish(NORTH, "raw.orders", b"rows=2\namount=55\n")
        ledger.publish(NORTH, "raw.refunds", b"deduction=7\n")
        metric = "mart.stats.net"
        ledger.subtract(NORTH, "finance@1", metric, "raw.orders.amount", "raw.refunds.deduction")
        result = ledger.upstream(NORTH, metric)
        self.assertEqual(result["value"], 48)
        self.assertEqual(result["parents"][0]["citation"]["start"], len(b"rows=2\n"))
        self.assertEqual(ledger.downstream(NORTH, "raw.orders.rows"), [])
        self.assertEqual(ledger.upstream(SOUTH, metric)["status"], "missing")
        ledger.publish(NORTH, "raw.orders", b"rows=2\ngross=55\n")
        with self.assertRaises(ValueError):
            ledger.subtract(NORTH, "finance@2", metric, "raw.orders.amount", "raw.refunds.deduction")
        stale = ledger.upstream(NORTH, metric)
        self.assertEqual(stale["job"], "finance@1")
        self.assertIsNone(stale["value"])
        self.assertEqual(stale["stale"], ["raw.orders.amount"])

    def test_column_snapshot_rejection_is_atomic(self):
        from factory.lineage import ColumnLedger

        ledger = ColumnLedger()
        ledger.publish(NORTH, "raw.amounts", b"gross=55\nrefund=5\n")
        ledger.subtract(NORTH, "alpha@1", "mart.sales.net", "raw.amounts.gross", "raw.amounts.refund")
        with self.assertRaises(ValueError):
            ledger.publish(NORTH, "raw.amounts", b"gross=5\ngross=20\n")
        self.assertEqual(ledger.upstream(NORTH, "mart.sales.net")["value"], 50)
