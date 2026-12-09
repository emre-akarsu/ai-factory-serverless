from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from factory.store import Store
from ops_monitor import COMPONENTS, audit_counts, indicator, observations, retirement, safe_labels, scan


def labels(end, k):
    return {"window_end":end,"components":{"rag":{"labeled":100,"correct":k,"paired":100,
            "mismatch":0,"reference_calls":100,"serving_calls":100}}}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.live=self.root/"audit.sqlite"
        self.ledger=self.root/"ledger.sqlite"
        self.store=Store(self.live)
        self.addCleanup(self.store.close)

    def test_reads_real_redacted_metrics_and_half_open_boundaries(self):
        for ts, delay, hit in ((10,1,True),(19,1500,False),(20,3000,False)):
            with patch("factory.store.time.time",return_value=ts):
                self.store.audit("confidential-tenant","secret-app","private-person","ask",
                                 {"latency_ms":delay,"cache_hit":hit,"blocked":False,"prompt":"do-not-export"})
        self.assertEqual(audit_counts(self.live,10,20),{"slow":(1,2),"miss":(1,2),"block":(0,2)})
        result=scan(self.live,self.ledger,10,20,10)
        self.assertTrue(all(x["status"]=="insufficient" for x in result["observations"]))
        self.assertNotIn("private-person",json.dumps(result))
        self.assertNotIn("do-not-export",json.dumps(result))

    def test_incident_recovery_missing_evidence_retry_and_immutable_events(self):
        first=scan(self.live,self.ledger,10,20,10,labels(20,20))
        self.assertIn("rag.error",first["open"])
        self.assertEqual(scan(self.live,self.ledger,10,20,10,labels(20,20)),first)
        with self.assertRaises(ValueError):
            scan(self.live,self.ledger,10,20,10,labels(20,99))
        sparse=scan(self.live,self.ledger,10,30,10)
        self.assertIn("rag.error",sparse["open"])
        for end in (40,60,70):
            result=scan(self.live,self.ledger,10,end,10,labels(end,100))
            self.assertEqual("rag.error" in result["open"],end!=70)
        self.assertIn({"metric":"rag.error","transition":"recovered"},result["transitions"])
        with sqlite3.connect(self.ledger) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM incidents")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE scans SET period=40")
        with self.assertRaises(ValueError):
            scan(self.live,self.ledger,10,75,10)
        with self.assertRaises(ValueError):
            scan(self.live,self.ledger,20,80,10)

    def test_rejects_identity_fields_inconsistent_counts_and_mixed_windows(self):
        for bad in ({"window_end":20,"components":{"some-user@example.org":{}}},
                    {"window_end":21,"components":{}},
                    {"window_end":20,"components":{},"sample_prompt":"private"},
                    labels(20,101), labels(20,True)):
            with self.assertRaises(ValueError):
                safe_labels(bad,20)
        with self.assertRaises(ValueError):
            observations(self.live,15,20,10,None)
        with self.assertRaises(ValueError):
            scan(self.live,self.live,10,20,10)

    def test_mix_requires_compatible_full_component_histogram(self):
        data=labels(20,100)
        rows=observations(self.live,10,20,10,data)
        self.assertEqual(next(r for r in rows if r["metric"]=="rag.mix_shift")["status"],"insufficient")
        for name in COMPONENTS-{"rag"}:
            data["components"][name]=dict.fromkeys(data["components"]["rag"],0)
        data["components"]["rag"]["serving_calls"]=0
        data["components"]["vector"]["serving_calls"]=100
        rows=observations(self.live,10,20,10,data)
        self.assertEqual(next(r for r in rows if r["metric"]=="rag.mix_shift")["status"],"alert")

    def test_concurrent_retry_and_private_ledger(self):
        args = (self.live, self.ledger, 10, 20, 10, labels(20, 30))
        with ThreadPoolExecutor(max_workers=3) as workers:
            reports = list(workers.map(lambda _: scan(*args), range(3)))
        self.assertEqual(reports[0], reports[2])
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM scans").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM incidents").fetchone()[0], 1)
        self.ledger.chmod(0o644)
        with self.assertRaises(ValueError):
            scan(*args)

    def test_baseline_aggregate_survives_source_retention(self):
        for when, hit in ((9, True), (19, False), (29, False)):
            with patch("factory.store.time.time", return_value=when):
                for _ in range(52):
                    self.store.audit("a", "b", "person", "ask", {"cache_hit":hit})
        first = scan(self.live, self.ledger, 10, 20, 10)
        self.assertIn("cache.miss_increase", first["open"])
        with sqlite3.connect(self.live) as db:
            db.execute("DELETE FROM audit_log WHERE time < 10")
        next_report = scan(self.live, self.ledger, 10, 30, 10)
        current = next(row for row in next_report["observations"] if row["metric"] == "cache.miss_increase")
        self.assertEqual(current["reference_n"], 52)
        self.assertEqual(current["status"], "alert")

    def test_complaint_labels_hold_population_alert(self):
        data = labels(20, 70)
        counts = data["components"]["rag"]
        counts.update(labeled=100, correct=30, sampling="complaints")
        def quality():
            return next(r for r in observations(self.live, 10, 20, 10, data) if r["metric"] == "rag.error")
        self.assertEqual(quality()["status"], "insufficient")
        counts["sampling"] = "representative"
        self.assertEqual(quality()["status"], "alert")
        counts["sampling"] = "free text"
        with self.assertRaises(ValueError):
            quality()

    def test_bounds_and_retirement(self):
        self.assertEqual(indicator("quality",(10,10),.2),{"metric":"quality","threshold":.2,"status":"insufficient"})
        self.assertEqual(indicator("quality",(22,100),.2)["status"],"uncertain")
        evidence={"window_days":8,"observed_calls":0,"active_routes":0,"credentials_revoked":True,
                  "restore_verified":True,"egress_inventory_complete":True,"retention_resolved":True}
        self.assertEqual(retirement(evidence)["status"],"ready_for_owner_review")
        self.assertEqual(retirement(dict(evidence,observed_calls=2,retention_resolved=False))["gaps"],
                         ["observed_calls","retention_resolved"])
        with self.assertRaises(ValueError):
            retirement(dict(evidence,observed_calls=True))


if __name__ == "__main__":
    unittest.main()
