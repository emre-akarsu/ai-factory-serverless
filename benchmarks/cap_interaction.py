"""Reproducible local capability trials for inventory rows 15–26."""
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_bytes,token_urlsafe
import struct
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from uuid import UUID
from unittest.mock import patch
import os

from connector_worker import Worker
from factory.actions import mcp_rpc
from interoperability.a2a_http import handle
from interoperability.mcp_stdio import Session
from lab_interaction import (
    CapabilitySession, MobileState, PcmSession, TrustRegistry, bounded_program,
    canonical, edge_route, render_card, run_package,
)

A=("a","ops","lee")
B=("b","ops","lee")


def run():
    panels=[]
    def panel(i,method,lim,impl):
        doc={"id":i,"method":method,"limitations":lim,"implementation":impl,"cases":[]}
        panels.append(doc)
        def check(name,inputs,expected,call):
            start=perf_counter_ns()
            try:
                actual=call()
            except (PermissionError,ValueError) as err:
                actual={"error":str(err)}
            elapsed=(perf_counter_ns()-start)/1_000_000
            doc["cases"].append({"name":name,"input":inputs,"expected":expected,"actual":actual,
                                 "passed":actual==expected,"elapsed_ms":round(elapsed,5)})
        return check

    with TemporaryDirectory() as folder:
        p=Path(folder)/"mobile.sqlite"
        db=MobileState(p)
        for who,kind,text in [(A,"started","begin"),(A,"response","done"),(B,"response","private")]:
            db.append(who,kind,text)
        ck=panel(15,"Persist two scoped streams, reopen SQLite and request the next page.",
                 "A polling cursor models mobile reconnection on one host. No push or native mobile client.",
                 "lab_interaction.MobileState.resume")
        ck("resume after disconnect",{"scope":A,"after":1},[{"seq":2,"kind":"response","body":"done"}],
           lambda:MobileState(p).resume(A,1))
        ck("neighbor receives own stream",{"scope":B,"after":0},[{"seq":1,"kind":"response","body":"private"}],lambda:db.resume(B))
        ck("caught up",{"after":2},[],lambda:db.resume(A,2))
        ck("page boundary",{"after":0,"limit":1},[1],lambda:[row["seq"] for row in db.resume(A,0,1)])

        ck=panel(16,"Negotiate a stateful MCP session, then send prompt and resource requests.",
                 "One public resource and prompt in the local session class. Existing wire panel covers shipped stdio tools.",
                 "lab_interaction.CapabilitySession.handle")
        sess=CapabilitySession()
        def rpc(method,params,session=sess):
            response=session.handle({"jsonrpc":"2.0","id":1,"method":method,"params":params})
            return response.get("result",response.get("error",{}).get("code"))
        ck("reject before handshake",{"method":"resources/list"},-32600,lambda:rpc("resources/list",{}))
        handshake=dict(protocolVersion="2025-11-25",capabilities={},clientInfo=dict(name="fixture",version="1"))
        rpc("initialize",handshake)
        sess.handle(dict(jsonrpc="2.0",method="notifications/initialized"))
        ck("read public policy",{"uri":sess.uri},"P1 incidents require on-call triage.",
           lambda:rpc("resources/read",dict(uri=sess.uri))["contents"][0]["text"])
        ck("unknown URI",{"uri":"factory://public/missing"},-32602,lambda:rpc("resources/read",{"uri":"factory://public/missing"}))
        ck("render prompt",{"name":"handoff","arguments":{"ticket":"P1-42"}},"Summarize ticket: P1-42",
           lambda:rpc("prompts/get",{"name":"handoff","arguments":{"ticket":"P1-42"}})["messages"][0]["content"]["text"])

        ck=panel(17,"Send an A2A message through the same JSON-RPC handler used by the independent HTTP service.",
                 "Single synchronous triage peer. The separate wire suite measures HTTP and authentication.",
                 "interoperability.a2a_http.handle")
        def msg(text,uid=str(UUID(int=7))):
            packet={"jsonrpc":"2.0","id":7,"method":"message/send","params":{"message":{
                    "kind":"message","role":"user","messageId":uid,"parts":[{"kind":"text","text":text}]}}}
            r=handle(packet)
            return r["error"]["code"] if "error" in r else r["result"]["parts"][0]["text"]
        ck("delegate priority one",{"message":"P1"},"P1 draft. Page the on-call engineer and open the incident channel.",lambda:msg("P1"))
        ck("unknown severity",{"message":"P8"},-32602,lambda:msg("P8"))
        ck("invalid message ID",{"messageId":"7"},-32602,lambda:msg("P1","7"))

        ck=panel(18,"Verify a canonical HMAC card against its issuer, origin pin, expiry and revocation.",
                 "Local pre-shared issuer keys and explicit hosts. No public-key federation or network discovery.",
                 "lab_interaction.TrustRegistry.admit")
        key=token_bytes(32)
        registry=TrustRegistry({"demo":(key,"agents.example")})
        card=dict(issuer="demo",endpoint="https://agents.example/triage",skill="triage",expires=60)
        signature=registry.signature(card,key)
        ck("approved signed card",{"card":card,"now":10},True,lambda:registry.admit(card,signature,10))
        ck("reject changed contents",{"change":"skill to billing after signing"},False,
           lambda:registry.admit({**card,"skill":"billing"},signature,10))
        foreign={**card,"endpoint":"https://other.example/triage"}
        ck("reject different audience",{"signed_origin":"other.example"},False,
           lambda:registry.admit(foreign,registry.signature(foreign,key),10))
        ck("reject at expiry",{"now":60},False,lambda:registry.admit(card,signature,60))
        registry.revoked.add("demo")
        ck("revoked issuer",{"issuer":"demo","revoked":True},False,lambda:registry.admit(card,signature,10))

        ck=panel(19,"Render a versioned text card, compare the precise HTML, and reject unsupported UI schemas.",
                 "Static server-side HTML fragments; no third-party interactive UI applications or browser embedding.",
                 "lab_interaction.render_card")
        card=dict(version="1",title="A & B",items=["<review>"])
        ck("escaped content",card,"<article><h2>A &amp; B</h2><ul><li>&lt;review&gt;</li></ul></article>",lambda:render_card(card))
        ck("unknown version",{**card,"version":"2"},{"error":"unsupported card"},lambda:render_card({**card,"version":"2"}))
        ck("oversized item list",{"items_count":21},{"error":"invalid card content"},lambda:render_card({**card,"items":["x"]*21}))

        ck=panel(20,"Submit synthetic 20 ms PCM frames through consent, sequence and interruption transitions.",
                 "Generated mono 16 kHz PCM16 only. No microphone, acoustic model, codec or production media transport.",
                 "lab_interaction.PcmSession.ingest")
        pcm=PcmSession()
        frame=struct.pack("<320h",*([-120,80]*160))
        ck("requires consent",{"consent":False},{"error":"recording consent required"},lambda:pcm.start(consent=False))
        epoch=pcm.start(consent=True)
        ck("measure PCM and advance cursor",{"samples":320,"wave":[-120,80],"sequence":0},
           {"milliseconds":20,"peak":120,"next_sequence":1},lambda:pcm.ingest(epoch,0,frame))
        ck("duplicate sequence",{"sequence":0},{"error":"stale or out-of-order frame"},lambda:pcm.ingest(epoch,0,frame))
        pcm.interrupt()
        ck("interrupt closes session",{"sequence":1},{"error":"session inactive"},lambda:pcm.ingest(epoch,1,frame))
        pcm.start(consent=True)
        ck("prior epoch rejected",{"sequence":0,"epoch":"previous"},{"error":"stale or out-of-order frame"},lambda:pcm.ingest(epoch,0,frame))

        ck=panel(21,"Run the offline ticket model and replay a versioned note edit after reconnect.",
                 "Local CPU simulation of two devices. Conflicts require user review; no mobile attestation or signed model-update service.",
                 "lab_interaction.edge_route / MobileState.sync_note")
        ck("local classification",{"prompt":"My invoice has a duplicate charge"},"billing",
           lambda:edge_route("My invoice has a duplicate charge"))
        ck("commit offline edit",{"scope":A,"note":"case","base":0,"text":"draft"},{"status":"saved","version":1},
           lambda:db.sync_note(A,"case",0,"draft"))
        ck("stale edit conflict",{"base":0,"text":"other-device"},{"status":"conflict","version":1},
           lambda:MobileState(p).sync_note(A,"case",0,"other-device"))
        ck("independent tenant version",{"scope":B,"base":0},{"status":"saved","version":1},lambda:db.sync_note(B,"case",0,"other"))

        ck=panel(22,"Invoke the deployed estimator's source tool via JSON-RPC with typed, bounded input.",
                 "Local typed dispatcher. The recorded Modal validation is a separate provider run.",
                 "factory.actions.mcp_rpc")
        def cost(args):
            reply=mcp_rpc({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"estimate_compute","arguments":args}})
            if "error" in reply:
                return reply["error"]["code"]
            r=reply["result"]
            return r.get("isError",False) if r.get("isError") else r["content"][0]["text"]
        for name,inp,out in [
            ("valid duration",{"minutes":90,"usd_per_hour":"0.20"},"USD 0.30"),
            ("boolean minutes",{"minutes":True,"usd_per_hour":"0.20"},True),
            ("unexpected input",{"minutes":1,"usd_per_hour":"1","extra":3},-32602)
        ]:
            ck(name,inp,out,lambda:cost(inp))

        ck=panel(23,"Issue a scoped broker grant, queue a dry-run CRM event, and revalidate credentials at dispatch.",
                 "Uses a random ephemeral in-process credential and loopback synthetic CRM. No privileged secrets or external requests.",
                 "connector_worker.Worker")
        worker=Worker(Path(folder)/"connector.db",A,clock=lambda:100)
        grant=worker.grant("northstar",60)
        key=token_urlsafe(32)
        worker.enqueue("one",grant,"northstar","pilot",100)
        with patch.dict(os.environ,{"FACTORY_CRM_PREVIEW_SECRET":key,"FACTORY_CRM_PREVIEW_ACCEPT_SHA256":"0"*64}):
            ck("stale credential",{"audience":"local preview","credential":"stale"},"credential_unavailable",
               lambda:worker.drain()[0]["status"])
            with patch.dict(os.environ,{"FACTORY_CRM_PREVIEW_ACCEPT_SHA256":sha256(key.encode()).hexdigest()}):
                ck("accepted credential",{"event":"one","account":"northstar"},"previewed",lambda:worker.drain()[0]["status"])
                worker.enqueue("two",grant,"northstar","pilot",100)
                worker.revoke(grant)
                ck("revoked before dispatch",{"event":"two","grant":"revoked"},"denied",lambda:worker.drain()[0]["status"])

        ck=panel(24,"Execute a finite integer instruction list inside an allowlisted interpreter with step and value limits.",
                 "This is an arithmetic DSL. General-purpose untrusted code, browser control, and OS isolation are not provided.",
                 "lab_interaction.bounded_program")
        program=[["push",4],["push",5],"mul"]
        ck("bounded product",{"program":program},20,lambda:bounded_program(program))
        ck("step limit",{"program":program,"budget":2},{"error":"instruction budget exceeded"},lambda:bounded_program(program,budget=2))
        ck("unknown opcode",{"program":["unknown"]},{"error":"invalid opcode or stack"},lambda:bounded_program(["unknown"]))
        ck("magnitude limit",{"program":[["push",999999],["push",2],"mul"]},{"error":"invalid result"},
           lambda:bounded_program([["push",999999],["push",2],"mul"]))

        ck=panel(25,"Admit a hash-pinned declarative skill manifest and execute the reviewed rollback planner.",
                 "Distribution is local. Only one built-in skill and one license are admitted. No remote package loader.",
                 "lab_interaction.run_package / factory.actions.invoke")
        manifest=dict(name="rollback",version="1.0",license="MIT",entry="rollback-plan",rights=["plan:read"])
        digest=sha256(canonical(manifest).encode()).hexdigest()
        ck("run approved skill",{"manifest":manifest,"service":"atlas"},"rollback_plan",
           lambda:run_package(manifest,digest,"atlas")["operation"])
        ck("changed release",{"version":"1.1","pin":"1.0"},{"error":"package changed"},
           lambda:run_package({**manifest,"version":"1.1"},digest,"atlas"))
        elevated={**manifest,"rights":["plan:write"]}
        ck("reviewed digest still needs allowed rights",{"rights":["plan:write"]},{"error":"package exceeds policy"},
           lambda:run_package(elevated,sha256(canonical(elevated).encode()).hexdigest(),"atlas"))

        ck=panel(26,"Bind a synthetic purchase approval to subject, nonce, payee, amount and expiry, then replay.",
                 "Internal synthetic USD ledger. No card network, settlement, refunds or real-money authority.",
                 "lab_interaction.MobileState.approve_purchase / purchase")
        intent=db.approve_purchase(A,"n1","Paper Co",450,60)
        ck("wrong payee",{"merchant":"Other Co","cents":450},"denied",lambda:db.purchase(A,intent,"Other Co",450,10))
        ck("wrong tenant",{"scope":B},"denied",lambda:db.purchase(B,intent,"Paper Co",450,10))
        ck("changed amount",{"cents":451},"denied",lambda:db.purchase(A,intent,"Paper Co",451,10))
        ck("approved terms",{"merchant":"Paper Co","cents":450,"now":10},"simulated_receipt",
           lambda:db.purchase(A,intent,"Paper Co",450,10))
        ck("same intent after reopening",{"repeat":"n1"},"already_recorded",lambda:MobileState(p).purchase(A,intent,"Paper Co",450,10))
        second=db.approve_purchase(A,"n2","Paper Co",100,30)
        ck("expired intent",{"expiry":30,"now":30},"expired",lambda:db.purchase(A,second,"Paper Co",100,30))
    return panels
