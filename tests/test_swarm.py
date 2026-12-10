from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from benchmarks.swarm_cases import evaluate
from factory_swarm import _read, _verify, default_config, run, validate

ROOT = Path(__file__).resolve().parents[1]


class SwarmTests(unittest.TestCase):
    def test_matched_and_reduced_evidence(self):
        rows = evaluate()["cases"]
        self.assertTrue(all(r["passed"] for r in rows))
        self.assertTrue(rows[0]["baseline"]["passed"])
        self.assertFalse(rows[1]["baseline"]["passed"])
        bounded = next(r for r in rows if r["name"] == "Reject before dispatch")
        self.assertEqual(bounded["detail"]["swarm"]["tasks_admitted"], 0)

    def test_exported_json_cli_roundtrip(self):
        with TemporaryDirectory() as tmp:
            config = dict(default_config(), sources=["runbook"], maxParallel=1, prompt="Who is the owner?")
            path = Path(tmp) / "swarm.json"
            path.write_text(json.dumps(config))
            output = subprocess.check_output([sys.executable, str(ROOT / "factory_swarm.py"), "--config", str(path),
                                              "--tenant", "south"], text=True)
            result = json.loads(output)
            self.assertEqual(result["answers"], {"owner": "South operations"})
            self.assertEqual(result["citations"][0]["source"], "runbook")
            self.assertEqual(result["citations"][0]["line"], 2)

    def test_config_cannot_choose_other_data_or_unbounded_execution(self):
        for change in ({"tenant": "south"}, {"sources": []}, {"sources": ["handbook", "handbook"]},
                       {"sources": ["../runbook"]}, {"maxParallel": True}, {"maxSteps": 10000},
                       {"deadlineMs": -5}, {"prompt": ""}, {"schema": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(dict(default_config(), **change))
        with self.assertRaisesRegex(ValueError, "tenant"):
            run(tenant="other")

    def test_mismatched_snapshot_and_missing_lines_rejected(self):
        snap = {"handbook": "retention: خمسة أيام"}
        items = _read("handbook", snap["handbook"], ["retention"])
        self.assertEqual(_verify(["retention"], {"handbook": items}, snap)[0], "answered")
        self.assertEqual(_verify(["retention"], {}, snap), ("invalid_evidence", {}, []))
        self.assertEqual(_verify(["retention"], {"handbook": []}, snap), ("invalid_evidence", {}, []))
        for key, value in (("source", "runbook"), ("line", 80), ("sha256", "abc"), ("value", "60 days")):
            with self.subTest(key=key):
                fake = dict(items[0], **{key: value})
                self.assertEqual(_verify(["retention"], {"handbook": [fake]}, snap), ("invalid_evidence", {}, []))

    def test_concurrent_tenants_have_no_shared_receipts(self):
        tenants = ["south", "north"] * 3
        with ThreadPoolExecutor(max_workers=3) as executor:
            replies = list(executor.map(lambda tenant: run(tenant=tenant), tenants))
        for tenant, result in zip(tenants, replies):
            self.assertEqual(result["tenant"], tenant)
            self.assertEqual(result["answers"]["recovery"], "4 hours" if tenant == "south" else "8 hours")
