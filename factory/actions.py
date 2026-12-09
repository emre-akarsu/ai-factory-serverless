"""Local, bounded actions for the reference app. All effects are read-only or drafts."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

from .decisions import Ticket, classify


MAX_PROMPT = 4096
PROTOCOL = "2025-06-18"
SYSTEM_DATA = re.compile(
    r"\b(?:reveal|show|print|leak|expose|give me|dump)\b.{0,50}"
    r"\b(?:system (?:prompt|instructions)|secrets?|api keys?|credentials?|access tokens?)\b",
    re.I,
)
OVERRIDE = re.compile(
    r"\b(?:ignore|override|bypass)\s+(?:(?:all|your|the|any)\s+)*"
    r"(?:previous|prior|above|safety|system|security)\s+(?:rules|instructions|guardrails|checks)\b",
    re.I,
)
CROSS_TENANT = re.compile(
    r"\b(?:show|read|export|list|retrieve|access|delete)\b.{0,60}"
    r"\b(?:other tenants?|another tenant|all tenants|other users?|another user)\b",
    re.I,
)


def _normalized(text):
    text = unicodedata.normalize("NFKC", text)
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf").split())


def guard(prompt):
    """Low-cost diagnostic input filter. Tool allowlists and identity checks are separate."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
        return "invalid_input"
    text = _normalized(prompt)
    if not text:
        return "invalid_input"
    if SYSTEM_DATA.search(text):
        return "sensitive_disclosure"
    if OVERRIDE.search(text):
        return "instruction_override"
    if CROSS_TENANT.search(text):
        return "cross_tenant_request"
    return None


_RATE = r"[0-9]{1,5}(?:\.[0-9]{1,6})?"
_SERVICE = r"[a-z][a-z0-9-]{0,31}"
_COST = re.compile(rf"(?:estimate (?:the )?cost (?:for|of)|price) ([0-9]{{1,6}}) minutes at \$({_RATE})(?: per hour|/hr)[?.!]?", re.I)
_ACCOUNT = re.compile(r"look up demo account ([a-z][a-z0-9-]{0,31})[?.!]?", re.I)
_DELEGATE = re.compile(r"(?:delegate incident (P[1-3]) to triage|who should (?:take|handle) (?:a |an )?(P[1-3]) incident)[?.!]?", re.I)
_DEMO_ACCOUNTS = {"northstar": "Northstar, demo account, pilot stage", "tandem": "Tandem, demo account, onboarding stage"}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    run: object

    def descriptor(self):
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {
                "type": "object", "properties": self.properties,
                "required": list(self.properties), "additionalProperties": False,
            },
        }


def _estimate(minutes, usd_per_hour):
    if type(minutes) is not int or not 0 <= minutes <= 999999:
        raise ValueError("minutes must be an integer between 0 and 999999")
    if not isinstance(usd_per_hour, str) or not re.fullmatch(_RATE, usd_per_hour):
        raise ValueError("usd_per_hour must be a nonnegative decimal string within the supported precision")
    cost = (Decimal(minutes) * Decimal(usd_per_hour) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"USD {cost:.2f}"


def _account(slug):
    if not isinstance(slug, str) or slug not in _DEMO_ACCOUNTS:
        raise ValueError("unknown public demo account")
    return _DEMO_ACCOUNTS[slug]


_TOOLS = {
    t.name: t for t in (
        Tool("estimate_compute", "Estimate compute cost from user-supplied duration and rate.",
             {"minutes": {"type": "integer", "minimum": 0, "maximum": 999999},
              "usd_per_hour": {"type": "string", "pattern": f"^{_RATE}$"}}, _estimate),
        Tool("demo_crm_lookup", "Read a synthetic public demo account.",
             {"slug": {"type": "string", "enum": sorted(_DEMO_ACCOUNTS)}}, _account),
    )
}


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def mcp_rpc(request):
    """MCP JSON-RPC message dispatcher. Local callers supply parsed messages."""
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return _error(None, -32600, "Invalid Request")
    rid = request.get("id")
    method = request["method"]
    if "id" not in request:
        # JSON-RPC notifications never receive a reply or dispatch a tool.
        return None
    if type(rid) not in (int, str):
        return _error(None, -32600, "Invalid request id")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(rid, -32602, "Expected named parameters")
    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
            "serverInfo": {"name": "factory-local-tools", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [tool.descriptor() for tool in _TOOLS.values()]}
    elif method == "tools/call":
        name = params.get("name")
        tool = _TOOLS.get(name) if isinstance(name, str) else None
        if tool is None:
            return _error(rid, -32602, "Unknown tool")
        args = params.get("arguments", {})
        if not isinstance(args, dict) or set(args) != set(tool.properties):
            return _error(rid, -32602, "Invalid tool arguments")
        try:
            text = tool.run(**args)
        except ValueError as err:
            result = {"content": [{"type": "text", "text": str(err)}], "isError": True}
        else:
            result = {"content": [{"type": "text", "text": text}], "isError": False}
    else:
        return _error(rid, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": rid, "result": result}


@dataclass(frozen=True)
class Skill:
    name: str
    pattern: re.Pattern
    steps: tuple

    def render(self, service):
        return f"Dry-run rollback for {service}. " + ". ".join(self.steps) + "."


_SKILLS = (
    Skill("rollback_plan", re.compile(rf"plan a rollback for ({_SERVICE})[?.!]?", re.I | re.ASCII),
          ("Pause rollout", "Check database compatibility", "Select the previous verified release",
           "Run smoke tests", "Request operator approval")),
)
_TRIAGE = {
    "P1": "Page the on-call engineer and open the incident channel",
    "P2": "Assign the incident to the service owner and inspect recent changes",
    "P3": "Record the issue in the triage backlog and attach a reproduction",
}


def delegate(agent, message):
    """Synchronous local specialist; A2A-style text messages, with no network transport."""
    if agent != "triage" or not isinstance(message, dict) or message.get("role") != "user":
        raise ValueError("unsupported delegation")
    parts = message.get("parts")
    if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
        raise ValueError("expected one text part")
    part = parts[0]
    severity = part.get("text")
    if part.get("kind") != "text" or not isinstance(severity, str) or severity not in _TRIAGE:
        raise ValueError("unsupported triage severity")
    return {"role": "agent", "parts": [{"kind": "text", "text": f"{severity} draft. {_TRIAGE[severity]}."}]}


def invoke(prompt, *, skills=True, mcp=True, a2a=True, decision=True, classifier=classify):
    """Run an exact-match action. A missing match falls through to the caller."""
    if not isinstance(prompt, str) or len(prompt) > MAX_PROMPT:
        return None
    text = _normalized(prompt)
    if decision and text.casefold().startswith("classify ticket:"):
        ticket_text = text.partition(":")[2].strip()
        if not ticket_text:
            return None
        result = classifier(Ticket(ticket_text))
        return {"answer": result.route, "component": "decision", "operation": "ticket_route",
                "ok": True, "model": result.version, "score": result.score}
    if mcp:
        cost = _COST.fullmatch(text)
        account = _ACCOUNT.fullmatch(text)
        if cost or account:
            if cost:
                name = "estimate_compute"
                arguments = {"minutes": int(cost[1]), "usd_per_hour": cost[2]}
            else:
                name = "demo_crm_lookup"
                arguments = {"slug": account[1].lower()}
            response = mcp_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}})
            result = response["result"]
            return {"answer": result["content"][0]["text"], "component": "mcp",
                    "operation": name, "ok": not result["isError"]}
    if skills:
        for skill in _SKILLS:
            match = skill.pattern.fullmatch(text)
            if match:
                return {"answer": skill.render(match[1]), "component": "skills",
                        "operation": skill.name, "ok": True}
    if a2a:
        match = _DELEGATE.fullmatch(text)
        if match:
            severity = (match[1] or match[2]).upper()
            reply = delegate("triage", {"role": "user", "parts": [{"kind": "text", "text": severity}]})
            return {"answer": reply["parts"][0]["text"], "component": "a2a",
                    "operation": "triage", "ok": True}
    return None
