import importlib.util
import itertools
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from benchmarks.cap_compute import run
from lab_compute import (AttentionState, Cell, FairQueue, Router, VOCAB, account, decode,
                         generate, placement, prefill, select_backend, verify_draft, array_generate)


class InferenceTests(unittest.TestCase):
    def test_exact_kv_and_draft_equivalence_across_64_prompts(self):
        for prompt in itertools.product(VOCAB, repeat=3):
            with self.subTest(prompt=prompt):
                tokens, work = generate(prompt, 8)
                baseline, baseline_work = generate(prompt, 8, reuse=False)
                self.assertEqual(tokens, baseline)
                self.assertLess(work, baseline_work)
                self.assertEqual(verify_draft(prompt, tokens), {"tokens":tokens, "accepted":8})
                altered = [tokens[0], next(t for t in VOCAB if t != tokens[1])]
                self.assertEqual(verify_draft(prompt, altered), {"tokens": tokens[:2], "accepted":1})

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "optional array runtime")
    def test_accelerator_array_math_on_cpu(self):
        import numpy
        for prompt in itertools.product(VOCAB,repeat=3):
            self.assertEqual(array_generate(prompt,8,numpy), generate(prompt,8)[0])

    def test_wire_roundtrip_and_compatibility(self):
        prompt = ["reply", "query", "evidence"]
        raw = json.loads(json.dumps(prefill(prompt).wire()))
        state = AttentionState.restore(raw)
        self.assertEqual(decode(state, 8), generate(prompt, 8)[0])
        invalid = [dict(raw,version="v2"), dict(raw,last="outside"), dict(raw,values=[]),
                   dict(raw,keys=[[float("nan"),1]] * len(prompt))]
        for data in invalid:
            with self.assertRaises(ValueError):
                AttentionState.restore(data)

    def test_input_limits(self):
        for prompt,count in [([],0),(["unknown"],1),(["query"]*64,1),(["query"],-1),(["query"],True)]:
            with self.assertRaises(ValueError):
                generate(prompt,count)
        with self.assertRaises(ValueError):
            verify_draft(["query"],["not_a_token"])
        self.assertEqual(generate(["query"]*64,0)[0],[])
        self.assertEqual(select_backend("cpu",False),"cpu")
        with self.assertRaises(ValueError):
            select_backend("accelerator",False,available=False)

    def test_scheduling_and_atomic_admission(self):
        q = FairQueue(capacity=5,per_tenant=2)
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(lambda i: q.offer("a",i), range(100))),2)
        self.assertTrue(q.offer("b",1))
        self.assertEqual([q.take()[0] for _ in range(3)],["a","b","a"])
        self.assertIsNone(q.take())
        self.assertEqual(placement([8,1,7,2],2)[1],[9,9])
        with self.assertRaises(ValueError):
            placement([1,-2],2)

    def test_unauthorized_cell_never_started_on_failover(self):
        primary = Cell("primary",["A"])
        other = Cell("other",["B"])
        self.addCleanup(primary.stop)
        self.addCleanup(other.stop)
        primary.healthy = False
        router = Router([primary,other])
        with self.assertRaises(ConnectionError):
            router.call("A", {"op":"generate","prompt":["query"],"count":1})
        self.assertEqual(other.starts,0)

    def test_energy_units_and_inputs(self):
        result=account(3600,8,watts=100,pue=1.2,grid_g_kwh=400,usd_hour=.5)
        self.assertEqual(result,dict(kwh=.12,grams_co2e=48,grams_per_accepted=6,usd=.5))
        for bad in (-1,float("inf"),float("nan")):
            with self.assertRaises(ValueError):
                account(bad,1,watts=20,pue=1.1,grid_g_kwh=100,usd_hour=.5)

    def test_all_compute_experiments_generate_serializable_matching_observations(self):
        reports=run()
        self.assertEqual({r["id"] for r in reports},{36,37,38,39,40,41,42,59})
        for report in reports:
            paired = [item for item in report["cases"] if "baseline" in item]
            self.assertTrue(paired, report["id"])
            for item in paired:
                baseline = item["baseline"]
                self.assertTrue(baseline["method"])
                self.assertEqual(baseline["passed"], baseline["actual"] == item["expected"])
            for item in report["cases"]:
                self.assertTrue(item["passed"],(report["id"],item))
        json.dumps(reports,allow_nan=False)
