"""Local MCP subprocess server. Stdout is reserved for newline-delimited JSON-RPC."""
import json
import sys

from factory.actions import mcp_rpc


VERSIONS = ("2025-11-25", "2025-06-18")
MAX_FRAME = 16384


def error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


class Session:
    def __init__(self, dispatch=mcp_rpc):
        self.dispatch = dispatch
        self.state = "new"

    def handle(self, req):
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            return error(None, -32600, "Invalid Request")
        rid = req.get("id")
        method = req["method"]
        if "id" not in req:
            if method == "notifications/initialized" and self.state == "starting":
                self.state = "ready"
            return None
        if type(rid) not in (int, str):
            return error(None, -32600, "Invalid request id")
        if method == "initialize":
            params = req.get("params")
            if self.state != "new":
                return error(rid, -32600, "Already initialized")
            if not isinstance(params, dict):
                return error(rid, -32602, "Expected initialization parameters")
            info = params.get("clientInfo")
            version = params.get("protocolVersion")
            if (not isinstance(version, str) or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(info, dict) or not all(isinstance(info.get(k), str) for k in ("name", "version"))):
                return error(rid, -32602, "Invalid client information")
            response = self.dispatch(req)
            response["result"]["protocolVersion"] = version if version in VERSIONS else VERSIONS[0]
            self.state = "starting"
            return response
        if self.state != "ready" and method != "ping":
            return error(rid, -32600, "Initialization required")
        return self.dispatch(req)


def serve(source, sink, dispatch=mcp_rpc):
    session = Session(dispatch)
    while True:
        frame = source.readline(MAX_FRAME + 1)
        if not frame:
            return
        if len(frame) > MAX_FRAME:
            response = error(None, -32600, "Frame exceeds local limit")
            # Stop before processing the tail of a rejected frame.
            sink.write(json.dumps(response).encode() + b"\n")
            sink.flush()
            return
        try:
            response = session.handle(json.loads(frame.decode("utf-8")))
        except (UnicodeError, ValueError, RecursionError):
            response = error(None, -32700, "Parse error")
        if response is not None:
            sink.write(json.dumps(response, separators=(",", ":")).encode() + b"\n")
            sink.flush()


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
