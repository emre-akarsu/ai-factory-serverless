"""A2A 0.3 synchronous Message exchange for the local triage specialist."""
import argparse
from contextlib import contextmanager
from functools import partial
import hmac
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
from threading import Thread
from uuid import UUID, uuid4

from factory.actions import delegate


MAX_BYTES = 16384
CARD = "/.well-known/agent-card.json"
ENDPOINT = "/a2a"


def agent_card(port):
    return {"protocolVersion": "0.3.0", "name": "Factory triage", "description": "Local severity-to-plan specialist",
            "url": f"http://127.0.0.1:{port}{ENDPOINT}", "preferredTransport": "JSONRPC", "version": "1.0.0",
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "skills": [{"id": "triage", "name": "Incident triage", "description": "Draft a P1, P2 or P3 plan",
                        "tags": ["support", "triage"], "examples": ["P1"]}],
            "securitySchemes": {"localToken": {"type": "http", "scheme": "bearer"}},
            "security": [{"localToken": []}]}


def _uuid(value):
    return isinstance(value, str) and len(value) == 36 and str(UUID(value)) == value.lower()


def error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def handle(req):
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or type(req.get("id")) not in (int, str):
        return error(None, -32600, "Invalid Request")
    rid = req["id"]
    if req.get("method") != "message/send":
        return error(rid, -32601, "Method not found")
    params = req.get("params")
    if not isinstance(params, dict) or not isinstance(params.get("message"), dict):
        return error(rid, -32602, "Expected a Message")
    message = params["message"]
    try:
        if message.get("kind") != "message" or not _uuid(message.get("messageId")):
            raise ValueError
        config = params.get("configuration", {})
        if not isinstance(config, dict) or not set(config).issubset({"acceptedOutputModes", "blocking"}):
            return error(rid, -32602, "Unsupported send configuration")
        if "acceptedOutputModes" in config:
            modes = config["acceptedOutputModes"]
            if not isinstance(modes, list) or "text/plain" not in modes:
                return error(rid, -32005, "Unsupported content type")
        if "blocking" in config and type(config["blocking"]) is not bool:
            return error(rid, -32602, "Invalid blocking option")
        if "taskId" in message or "contextId" in message:
            return error(rid, -32602, "Only standalone synchronous text messages are supported")
        out = delegate("triage", message)
    except ValueError:
        return error(rid, -32602, "Expected a user Message with a UUID and one P1/P2/P3 text part")
    return {"jsonrpc": "2.0", "id": rid, "result": {**out, "kind": "message", "messageId": str(uuid4()),
                                                     "referenceTaskIds": []}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def _write(self, status, value):
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        port = self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._write(403, {"error": "Local Host header required"})
            return False
        if self.headers.get("Origin") is not None:
            self._write(403, {"error": "Browser origins are unsupported"})
            return False
        return True

    def do_GET(self):
        if not self._local():
            return
        if self.path == CARD:
            self._write(200, agent_card(self.server.server_port))
        else:
            self._write(404, {"error": "Not found"})

    def do_POST(self):
        if not self._local():
            return
        if self.path != ENDPOINT:
            return self._write(404, {"error": "Not found"})
        supplied = self.headers.get("Authorization", "").encode("latin1")
        if not hmac.compare_digest(supplied, self.server.auth):
            return self._write(401, {"error": "Bearer authentication required"})
        if self.headers.get_content_type() != "application/json":
            return self._write(415, {"error": "Expected application/json"})
        raw_size = self.headers.get("Content-Length", "")
        if not raw_size.isascii() or not raw_size.isdigit() or len(raw_size) > 7 or len(self.headers.get_all("Content-Length", [])) != 1 or self.headers.get("Transfer-Encoding"):
            return self._write(400, {"error": "A single Content-Length is required"})
        size = int(raw_size)
        if not 1 <= size <= MAX_BYTES:
            return self._write(413, {"error": "Request outside local size limit"})
        try:
            req = json.loads(self.rfile.read(size).decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            return self._write(200, error(None, -32700, "Parse error"))
        self._write(200, handle(req))


def make_server(port, token):
    if not isinstance(token, str) or not token.isascii() or not token.isalnum() or len(token) < 32:
        raise ValueError("Local peer token must contain at least 32 ASCII letters or digits")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.auth = ("Bearer " + token).encode("ascii")
    return server


@contextmanager
def running_server(token):
    with make_server(0, token) as server:
        thread = Thread(target=partial(server.serve_forever, poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def request(port, path, payload=None, token=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    try:
        conn.request("GET" if payload is None else "POST", path,
                     body=None if payload is None else json.dumps(payload).encode(), headers=headers)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())
    finally:
        conn.close()


def client(port, token, severity, *, enabled=True):
    if not enabled:
        return None
    status, card = request(port, CARD)
    if status != 200 or card.get("protocolVersion") != "0.3.0" or card.get("url") != agent_card(port)["url"]:
        raise ValueError("Unexpected local agent card")
    rid = str(uuid4())
    payload = {"jsonrpc": "2.0", "id": rid, "method": "message/send", "params": {"message": {
        "kind": "message", "role": "user", "messageId": str(uuid4()), "parts": [{"kind": "text", "text": severity}]}}}
    status, value = request(port, ENDPOINT, payload, token)
    if status != 200 or value.get("id") != rid or "result" not in value:
        raise ValueError("Peer request failed")
    return value["result"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve", "send", "demo"])
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--severity", choices=["P1", "P2", "P3"], default="P1")
    args = parser.parse_args()
    if args.command == "demo":
        transient_token = secrets.token_hex(32)
        with running_server(transient_token) as ephemeral_port:
            print(json.dumps(client(ephemeral_port, transient_token, args.severity)))
        raise SystemExit(0)
    token = os.environ.get("FACTORY_PEER_TOKEN")
    if not token:
        parser.error("Set FACTORY_PEER_TOKEN in the process environment")
    if args.command == "serve":
        with make_server(args.port, token) as service:
            service.serve_forever()
    else:
        print(json.dumps(client(args.port, token, args.severity)))
