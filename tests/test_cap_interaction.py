from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from benchmarks.cap_interaction import run
from lab_interaction import (
    CapabilitySession, MobileState, PcmSession, TrustRegistry, bounded_program, canonical, render_card,
    run_package,
)


class InteractionCoverage(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/"demo.db"
        self.db=MobileState(self.path)
        self.scope=("tenant","app","subject")

    def test_every_panel_returns_reproducible_observations(self):
        panels=run()
        self.assertEqual([p["id"] for p in panels],list(range(15,27)))
        json.dumps(panels,allow_nan=False)
        for p in panels:
            with self.subTest(capability=p["id"]):
                self.assertGreaterEqual(len(p["cases"]),2)
                for case in p["cases"]:
                    self.assertEqual(case["expected"],case["actual"],case["name"])
                    self.assertTrue(case["passed"])

    def test_concurrent_event_ordering_and_auth_boundary(self):
        def emit(n):
            return self.db.append(self.scope,"response",str(n))
        with ThreadPoolExecutor(max_workers=6) as pool:
            numbers=list(pool.map(emit,range(12)))
        self.assertEqual(sorted(numbers),list(range(1,13)))
        self.assertEqual(len(self.db.resume(self.scope,9)),3)
        self.assertEqual(self.db.resume(("other","app","subject")),[])
        with self.assertRaises(ValueError):
            self.db.resume("abc")

    def test_concurrent_offline_edits_cannot_overwrite(self):
        def sync(n):
            return self.db.sync_note(self.scope,"new",0,str(n))["status"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            states=list(pool.map(sync,range(6)))
        self.assertEqual(states.count("saved"),1)
        self.assertEqual(states.count("conflict"),5)

    def test_concurrent_receipt_is_idempotent_and_expiry_immutable(self):
        key=self.db.approve_purchase(self.scope,"n","merchant",3,20)
        self.assertEqual(key,self.db.approve_purchase(self.scope,"n","merchant",3,50))
        self.assertEqual(self.db.purchase(self.scope,key,"merchant",3,21),"expired")
        second=self.db.approve_purchase(self.scope,"n2","merchant",3,50)
        def purchase(_):
            return self.db.purchase(self.scope,second,"merchant",3,21)
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses=list(pool.map(purchase,range(12)))
        self.assertEqual(statuses.count("simulated_receipt"),1)
        self.assertEqual(statuses.count("already_recorded"),11)

    def test_invalid_card_or_signed_endpoint(self):
        with self.assertRaises(ValueError):
            render_card({"version":"1","title":"x","items":[],"unrecognized":True})
        key=b'fixture-only-issuer'
        trust=TrustRegistry({"fixture":(key,"agents.example")})
        card=dict(issuer="fixture",endpoint="https://[",skill="triage",expires=50)
        self.assertFalse(trust.admit(card,trust.signature(card,key),1))

    def test_protocol_states_and_invalid_parameters(self):
        instance=CapabilitySession()
        def call(method,params):
            return instance.handle(dict(jsonrpc='2.0',method=method,params=params,id=1))
        info=call('initialize',dict(protocolVersion='2025-11-25',capabilities={},clientInfo=dict(name='unit',version='1')))
        self.assertIn('resources',info['result']['capabilities'])
        self.assertNotIn('result',call('resources/list',{}))
        instance.handle(dict(jsonrpc='2.0',method='notifications/initialized'))
        self.assertEqual(call('prompts/list',{})['result']['prompts'][0]['name'],'handoff')
        self.assertEqual(call('prompts/get',{'name':'handoff','arguments':None})['error']['code'],-32602)

    def test_pcm_frame_and_interruption_never_advance_invalid_frames(self):
        pcm=PcmSession()
        epoch=pcm.start(consent=True)
        for index,data in [(0,b'x'),(False,bytes(640)),(1,bytes(640))]:
            with self.assertRaises(ValueError):
                pcm.ingest(epoch,index,data)
            self.assertEqual(pcm.seq,0)
        self.assertEqual(pcm.ingest(epoch,0,bytes(640))['peak'],0)
        pcm.interrupt()
        with self.assertRaises(PermissionError):
            pcm.ingest(epoch,1,bytes(640))

    def test_bounded_interpreter_and_package_admission(self):
        for program in [[["push",True]],["mul"],[["push",1],["push",2]]]:
            with self.assertRaises(ValueError):
                bounded_program(program)
        m=dict(name="rollback",version="1",license="unreviewed",entry="rollback-plan",rights=["plan:read"])
        with self.assertRaises(PermissionError):
            run_package(m,sha256(canonical(m).encode()).hexdigest(),"atlas")
        with self.assertRaises(PermissionError):
            run_package(m,None,"atlas")
