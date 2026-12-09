import asyncio
from io import BytesIO
import importlib.util
import json
import secrets
import sys
import unittest
from uuid import uuid4

from benchmarks.protocol_cases import ROOT, subprocess_calls
from interoperability.a2a_http import CARD, ENDPOINT, client, request, running_server
from interoperability.mcp_stdio import MAX_FRAME, Session, serve


class MCPWireTests(unittest.TestCase):
    def test_real_stdio_session(self):
        replies = subprocess_calls()
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertIn("estimate_compute", {t["name"] for t in replies[1]["result"]["tools"]})
        self.assertEqual(replies[2]["result"]["content"][0]["text"], "USD 0.30")

    def test_negotiation_and_initialization_gate(self):
        for requested, expected in [("2025-06-18", "2025-06-18"), ("9999-99-99", "2025-11-25")]:
            session = Session()
            req = {"id": 0, "jsonrpc": "2.0", "method": "tools/list"}
            self.assertIn("error", session.handle(req))
            init = {**req, "method": "initialize", "params": {"clientInfo": {"name": "x", "version": "1"},
                    "capabilities": {}, "protocolVersion": requested}}
            self.assertEqual(session.handle(init)["result"]["protocolVersion"], expected)
            self.assertIn("error", session.handle(req))
            session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertIn("result", session.handle(req))

    def test_frame_limits_and_parse_errors(self):
        for raw, code in [(b"bad json\n", -32700), (b"x" * (MAX_FRAME+1), -32600)]:
            out = BytesIO()
            serve(BytesIO(raw), out)
            self.assertEqual(json.loads(out.getvalue())["error"]["code"], code)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Optional independent MCP Python SDK is unavailable")
    def test_independent_mcp_sdk(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run():
            params = StdioServerParameters(command=sys.executable, args=["-m", "interoperability.mcp_stdio"], cwd=ROOT)
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    response = await session.initialize()
                    self.assertEqual(response.protocolVersion, "2025-11-25")
                    tools = await session.list_tools()
                    self.assertIn("estimate_compute", {tool.name for tool in tools.tools})
                    reply = await session.call_tool("estimate_compute", {"minutes": 45, "usd_per_hour": "0.4"})
                    self.assertFalse(reply.isError)
                    self.assertEqual(reply.content[0].text, "USD 0.30")
        asyncio.run(run())


class AgentWireTests(unittest.TestCase):
    def setUp(self):
        self.token = secrets.token_hex(32)
        self.server = running_server(self.token)
        self.port = self.server.__enter__()
        self.addCleanup(self.server.__exit__, None, None, None)

    def payload(self):
        return {"jsonrpc": "2.0", "id": 37, "method": "message/send", "params": {"message": {
            "kind": "message", "role": "user", "messageId": str(uuid4()), "parts": [{"kind": "text", "text": "P1"}]}}}

    def test_discovery_and_authenticated_message(self):
        status, card = request(self.port, CARD)
        self.assertEqual((status, card["protocolVersion"]), (200, "0.3.0"))
        self.assertNotIn(self.token, str(card))
        self.assertEqual(request(self.port, ENDPOINT, self.payload())[0], 401)
        self.assertEqual(request(self.port, ENDPOINT, self.payload(), "wrong")[0], 401)
        message = client(self.port, self.token, "P1")
        self.assertEqual((message["kind"], message["role"]), ("message", "agent"))
        self.assertIn("on-call", message["parts"][0]["text"])

    def test_invalid_messages(self):
        for key, value in [("messageId", "invalid"), ("messageId", "x"*36), ("role", "agent"),
                           ("kind", "task"), ("parts", [{"kind": "data", "data": {"x": 1}}])]:
            req = self.payload()
            req["params"]["message"][key] = value
            status, reply = request(self.port, ENDPOINT, req, self.token)
            self.assertEqual((status, reply["id"], reply["error"]["code"]), (200, 37, -32602))
        req = self.payload()
        req["method"] = "tasks/sendSubscribe"
        self.assertEqual(request(self.port, ENDPOINT, req, self.token)[1]["error"]["code"], -32601)

    def test_disabled_peer_never_connects(self):
        self.assertIsNone(client(0, "unused", "P3", enabled=False))
