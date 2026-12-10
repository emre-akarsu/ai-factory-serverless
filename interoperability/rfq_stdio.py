"""Procurement MCP adapter for a trusted local Factory. Business rules live in the core."""
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from factory.actions import mcp_rpc
from factory.rfq import READ, WRITES
from .mcp_stdio import error, serve

DESCRIPTIONS = {
    "search_suppliers":"List the synthetic supplier catalogue.",
    "get_status":"Read the current status by RFQ ID or approval ID.",
    "compare_quotes":"Compare synthetic quotes for the same request quantity.",
    "create_rfq_draft":"Create a procurement draft and return its ID and human review link.",
    "edit_rfq_draft":"Edit a draft by ID.",
    "request_po_approval":"Request human review of a draft. This creates no purchase order.",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def adapter(origin, grant):
    parsed = urlsplit(origin)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1","localhost","::1")
            or parsed.username or parsed.password or parsed.path not in ("","/") or parsed.query or parsed.fragment):
        raise ValueError("Configure a local HTTP origin for the pilot.")
    endpoint = origin.rstrip("/") + "/v1/rfq/agent"
    transport = build_opener(ProxyHandler({}), NoRedirect())
    tools = []
    for name, fields in (READ | WRITES).items():
        props = {k: {"type":"integer" if k == "units" else "string"} for k in fields}
        if name in WRITES:
            props["idempotency_key"] = {"type":"string","minLength":8,"maxLength":96}
        schema = {"type":"object","properties":props,"required":list(props),"additionalProperties":False}
        if name == "get_status":
            props["approval_id"] = {"type":"string"}
            del schema["required"]
            schema["oneOf"] = [{"required":["rfq_id"]},{"required":["approval_id"]}]
        tools.append({"name":name,"description":DESCRIPTIONS[name],"inputSchema":schema,
            "annotations":{"readOnlyHint":name in READ,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}})

    def dispatch(req):
        method = req["method"]
        if method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            params = req.get("params")
            if not isinstance(params,dict) or not isinstance(params.get("arguments",{}),dict):
                return error(req["id"],-32602,"Expected tool arguments.")
            args = dict(params.get("arguments",{}))
            action = params.get("name")
            key = args.pop("idempotency_key",None)
            payload = json.dumps({"action":action,"args":args,"key":key}).encode()
            request = Request(endpoint,data=payload,headers={"Content-Type":"application/json","Authorization":"Bearer "+grant})
            try:
                with transport.open(request,timeout=5) as response:
                    data = json.load(response)
                if "view" in data:
                    data["view"] = origin.rstrip("/") + data["view"]
                result = {"content":[{"type":"text","text":json.dumps(data,ensure_ascii=True)}],"isError":False}
            except HTTPError as exc:
                try:
                    message = json.load(exc)["error"]
                except (ValueError,KeyError):
                    message = "Factory refused this request."
                result = {"content":[{"type":"text","text":message}],"isError":True}
            except (URLError,TimeoutError):
                result = {"content":[{"type":"text","text":"Factory is unavailable."}],"isError":True}
        else:
            return mcp_rpc(req)
        return {"jsonrpc":"2.0","id":req["id"],"result":result}
    return dispatch


if __name__ == "__main__":
    serve(sys.stdin.buffer,sys.stdout.buffer,adapter(os.getenv("FACTORY_ORIGIN","http://127.0.0.1:8180"),
                                                     os.environ["FACTORY_RFQ_GRANT"]))
