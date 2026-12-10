import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

from factory.rfq import Fault, Procurement, encoded
from factory.web import make_server
from interoperability.rfq_stdio import adapter
from interoperability.mcp_stdio import Session


class ProcurementTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "runtime.sqlite"
        self.core = Procurement(self.path)
        self.owner = encoded({"tenant":"demo","app":"ops","user":"operator"})
        self.token = self.human("issue_grant",{"cap_pence":40000,"allow_review":True})["grant"]

    def human(self, action, args, key=None):
        return self.core.call(owner=self.owner,action=action,args=args,key=key)

    def agent(self, action, args, key=None):
        return self.core.call(credential=self.token,action=action,args=args,key=key)

    def test_shared_object_and_review(self):
        args = {"supplier":"alder","units":2}
        with ThreadPoolExecutor(4) as pool:
            replies = list(pool.map(lambda _:self.agent("create_rfq_draft",args,"duplicate-key"),range(4)))
        self.assertEqual(len({r["rfq_id"] for r in replies}),1)
        item = replies[0]
        self.assertEqual(self.human("get_status",{"rfq_id":item["rfq_id"]}),item)
        self.assertEqual(len(self.human("inbox",{})["items"]),1)
        with self.assertRaises(Fault):
            self.agent("edit_rfq_draft",{**args,"rfq_id":item["rfq_id"]},"duplicate-key")
        approval = self.agent("request_po_approval",{"rfq_id":item["rfq_id"]},"request-review")
        self.assertEqual(self.agent("get_status",{"approval_id":approval["approval_id"]}),approval)
        for tool in ("approve","pay","sign","delete","return_to_draft","issue_grant"):
            with self.assertRaises(Fault):
                self.agent(tool,{"rfq_id":item["rfq_id"]},"test-guard")
        with self.assertRaises(Fault):
            self.core.call(owner="other",action="get_status",args={"rfq_id":item["rfq_id"]})
        self.assertEqual(self.human("return_to_draft",{"rfq_id":item["rfq_id"]},"return-01")["status"],"Draft")

    def test_revocation_and_limits(self):
        with self.assertRaises(Fault):
            self.agent("create_rfq_draft",{"supplier":"north","units":3},"large-draft")
        item = self.agent("create_rfq_draft",{"supplier":"vale","units":1},"new-draft")
        new = self.human("issue_grant",{"cap_pence":40000,"allow_review":False})
        with self.assertRaises(Fault):
            self.agent("search_suppliers",{})
        self.token = new["grant"]
        with self.assertRaises(Fault):
            self.agent("request_po_approval",{"rfq_id":item["rfq_id"]},"proposal-key")
        self.human("revoke_grant",{},"revoke-key")
        with self.assertRaises(Fault):
            self.agent("search_suppliers",{})
        self.assertIn("revoked",[x["outcome"] for x in self.human("inbox",{})["events"]])
        with sqlite3.connect(self.path) as db:
            self.assertNotIn(self.token," ".join(db.iterdump()))

    def test_actual_transport_and_forget(self):
        secret = "operator-test-only-credential"
        server = make_server(("127.0.0.1",0),self.path,secret)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        origin = "http://127.0.0.1:"+str(server.server_port)
        def call(path,body):
            req=Request(origin+path,data=json.dumps(body).encode(),headers={"Authorization":"Bearer "+secret,"Content-Type":"application/json"})
            with urlopen(req) as response:
                return json.load(response)
        session=Session(adapter(origin,self.token))
        session.handle({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","clientInfo":{"name":"test","version":"1"},"capabilities":{}}})
        session.handle({"jsonrpc":"2.0","method":"notifications/initialized"})
        args={"supplier":"vale","units":1,"idempotency_key":"transport-key"}
        req={"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"create_rfq_draft","arguments":args}}
        result=json.loads(session.handle(req)["result"]["content"][0]["text"])
        self.assertEqual(call("/v1/rfq",{"action":"inbox"})["items"][0]["rfq_id"],result["rfq_id"])
        self.assertTrue(result["view"].startswith(origin+"/rfq#"))
        for page in ("/rfq", "/rfq/", "/rfq?source=mobile", "/rfq/?source=mobile"):
            with self.subTest(page=page), urlopen(origin+page) as response:
                self.assertIn(b"Procurement workspace",response.read())
        call("/v1/forget",{})
        self.assertEqual(call("/v1/rfq",{"action":"inbox"})["items"],[])
        self.assertTrue(session.handle(req)["result"]["isError"])
