"""Offline interaction components for scoped agents. All money movements are synthetic."""
from contextlib import closing, contextmanager
from hashlib import sha256
from html import escape
import hmac
import json
from pathlib import Path
import sqlite3
import struct
from urllib.parse import urlsplit

from factory.actions import invoke
from factory.decisions import Ticket, classify
from interoperability.mcp_stdio import Session, error


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def scoped(scope):
    if not isinstance(scope, (tuple, list)) or len(scope) != 3 or not all(isinstance(item, str) and 0 < len(item) <= 120 for item in scope):
        raise ValueError("invalid principal")
    return canonical(list(scope))


def integer(value, name, low=0, high=2**31-1):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid " + name)
    return value


class MobileState:
    """Single-host durable cursor, optimistic offline writes, and synthetic payment ledger."""
    def __init__(self, path):
        self.path = Path(path)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS messages(
                    scope TEXT, seq INTEGER, kind TEXT, body TEXT, PRIMARY KEY(scope,seq));
                CREATE TABLE IF NOT EXISTS notes(
                    scope TEXT, name TEXT, version INTEGER, text TEXT, PRIMARY KEY(scope,name));
                CREATE TABLE IF NOT EXISTS grants(
                    scope TEXT, id TEXT, terms TEXT, expires INTEGER, done INTEGER DEFAULT 0,
                    PRIMARY KEY(scope,id));
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def append(self, scope, kind, body):
        if kind not in {"started","response","complete"} or not isinstance(body,str) or len(body)>4096:
            raise ValueError("invalid event")
        principal = scoped(scope)
        with self.transaction() as db:
            seq = db.execute("SELECT coalesce(max(seq),0)+1 FROM messages WHERE scope=?", (principal,)).fetchone()[0]
            db.execute("INSERT INTO messages VALUES (?,?,?,?)", (principal,seq,kind,body))
        return seq

    def resume(self, scope, cursor=0, limit=50):
        integer(cursor, "cursor")
        integer(limit, "limit", 1, 100)
        with self.transaction() as db:
            rows = db.execute("SELECT seq,kind,body FROM messages WHERE scope=? AND seq>? ORDER BY seq LIMIT ?",
                              (scoped(scope),cursor,limit))
            return [dict(seq=n,kind=k,body=b) for n,k,b in rows]

    def sync_note(self, scope, name, expected, text):
        integer(expected, "revision")
        if not isinstance(name,str) or not 1 <= len(name) <= 80 or not isinstance(text,str) or len(text)>4096:
            raise ValueError("invalid note")
        principal=scoped(scope)
        with self.transaction() as db:
            row=db.execute("SELECT version FROM notes WHERE scope=? AND name=?", (principal,name)).fetchone()
            version=row[0] if row else 0
            if version != expected:
                return {"status":"conflict","version":version}
            version+=1
            db.execute("INSERT OR REPLACE INTO notes VALUES (?,?,?,?)", (principal,name,version,text))
            return {"status":"saved","version":version}

    def approve_purchase(self, scope, nonce, merchant, cents, expires):
        """A trusted operator approves a fixed payee/amount before agent dispatch."""
        integer(cents,"amount",1,100_000)
        integer(expires,"expiry")
        if not all(isinstance(v,str) and 1<=len(v)<=120 for v in (nonce,merchant)):
            raise ValueError("missing purchase identifier")
        terms=canonical([nonce,merchant,cents,"USD"])
        principal=scoped(scope)
        intent=sha256(canonical([principal,terms]).encode()).hexdigest()
        with self.transaction() as db:
            db.execute("INSERT INTO grants(scope,id,terms,expires) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                       (principal,intent,terms,expires))
        return intent

    def purchase(self,scope,intent,merchant,cents,now):
        integer(now,"time")
        integer(cents,"amount",1,100_000)
        principal=scoped(scope)
        with self.transaction() as db:
            row=db.execute("SELECT terms,expires,done FROM grants WHERE scope=? AND id=?", (principal,intent)).fetchone()
            if not row:
                return "denied"
            _,approved_merchant,approved_cents,_=json.loads(row[0])
            if (merchant,cents)!=(approved_merchant,approved_cents):
                return "denied"
            if row[2]:
                return "already_recorded"
            if now>=row[1]:
                return "expired"
            db.execute("UPDATE grants SET done=1 WHERE scope=? AND id=?", (principal,intent))
            return "simulated_receipt"


class CapabilitySession(Session):
    """MCP session with one public resource and one fixed formatting prompt."""
    uri="factory://public/triage-policy"

    def handle(self, request):
        if not isinstance(request,dict):
            return super().handle(request)
        method=request.get("method")
        if method=="initialize":
            result=super().handle(request)
            if result and "result" in result:
                result["result"]["capabilities"].update(resources={},prompts={})
            return result
        if (self.state!="ready" or method not in {"resources/list","resources/read","prompts/list","prompts/get"}
                or request.get("jsonrpc")!="2.0" or type(request.get("id")) not in (int,str)):
            return super().handle(request)
        rid=request["id"]
        params=request.get("params",{})
        if not isinstance(params,dict):
            return error(rid,-32602,"Invalid parameters")
        if method=="resources/list":
            result={"resources":[{"uri":self.uri,"name":"triage-policy","mimeType":"text/plain"}]}
        elif method=="resources/read" and params.get("uri")==self.uri:
            result={"contents":[{"uri":self.uri,"mimeType":"text/plain","text":"P1 incidents require on-call triage."}]}
        elif method=="prompts/list":
            result={"prompts":[{"name":"handoff","arguments":[{"name":"ticket","required":True}]}]}
        elif method=="prompts/get" and params.get("name")=="handoff":
            args=params.get("arguments")
            if not isinstance(args,dict) or set(args)!={"ticket"} or not isinstance(args["ticket"],str) or len(args["ticket"])>120:
                return error(rid,-32602,"Invalid handoff arguments")
            result={"messages":[{"role":"user","content":{"type":"text","text":"Summarize ticket: "+args["ticket"]}}]}
        else:
            return error(rid,-32602,"Unknown resource or prompt")
        return {"jsonrpc":"2.0","id":rid,"result":result}


class TrustRegistry:
    """Operator-configured shared-key issuers and pinned origins. No network requests."""
    def __init__(self,issuers):
        self.issuers=dict(issuers)
        self.revoked=set()

    @staticmethod
    def signature(payload,key):
        return hmac.digest(key,canonical(payload).encode(),"sha256").hex()

    def admit(self,payload,signature,now):
        if not isinstance(payload,dict) or set(payload)!={"issuer","endpoint","skill","expires"}:
            return False
        issuer=payload["issuer"]
        if not isinstance(issuer,str) or issuer not in self.issuers or issuer in self.revoked:
            return False
        key,origin=self.issuers[issuer]
        if not isinstance(signature,str) or not signature.isascii() or not hmac.compare_digest(signature,self.signature(payload,key)):
            return False
        if type(payload["expires"]) is not int or type(now) is not int or now>=payload["expires"]:
            return False
        if not isinstance(payload["endpoint"],str) or not isinstance(payload["skill"],str) or not payload["skill"]:
            return False
        try:
            url=urlsplit(payload["endpoint"])
        except ValueError:
            return False
        return url.scheme=="https" and url.netloc==origin and not url.username and not url.fragment


def render_card(card):
    """Render a closed declarative card schema, including only escaped text."""
    if not isinstance(card,dict) or set(card)!={"version","title","items"} or card["version"]!="1":
        raise ValueError("unsupported card")
    items=card["items"]
    if not isinstance(card["title"],str) or len(card["title"])>256 or not isinstance(items,list) or len(items)>20:
        raise ValueError("invalid card content")
    if not all(isinstance(x,str) and len(x)<=512 for x in items):
        raise ValueError("invalid card item")
    return "<article><h2>"+escape(card["title"])+"</h2><ul>"+"".join("<li>"+escape(i)+"</li>" for i in items)+"</ul></article>"


class PcmSession:
    """Receive one mono 16-bit 16 kHz frame (20 ms) at a time and discard raw audio."""
    frame_bytes=640

    def __init__(self):
        self.epoch=0
        self.seq=0
        self.consent=False

    def start(self,*,consent):
        if consent is not True:
            raise PermissionError("recording consent required")
        self.interrupt()
        self.consent=True
        return self.epoch

    def interrupt(self):
        self.epoch+=1
        self.seq=0
        self.consent=False

    def ingest(self,epoch,seq,data):
        if not self.consent:
            raise PermissionError("session inactive")
        if type(epoch) is not int or type(seq) is not int or epoch!=self.epoch or seq!=self.seq:
            raise ValueError("stale or out-of-order frame")
        if not isinstance(data,bytes) or len(data)!=self.frame_bytes:
            raise ValueError("expected 20 ms PCM16 frame")
        samples=struct.unpack("<320h",data)
        self.seq+=1
        return {"milliseconds":20,"peak":max(abs(s) for s in samples),"next_sequence":self.seq}


def edge_route(text):
    return classify(Ticket(text)).route


def bounded_program(instructions,*,budget=16):
    """Closed integer-stack VM. No names, external effects, calls, jumps or recursion."""
    integer(budget,"budget",1,128)
    if not isinstance(instructions,list) or not 1<=len(instructions)<=budget:
        raise ValueError("instruction budget exceeded")
    stack=[]
    for instruction in instructions:
        if isinstance(instruction,list) and len(instruction)==2 and instruction[0]=="push":
            stack.append(integer(instruction[1],"operand",-1_000_000,1_000_000))
        elif instruction in ("add","min","mul") and len(stack)>=2:
            right,left=stack.pop(),stack.pop()
            result=left+right if instruction=="add" else left*right if instruction=="mul" else min(left,right)
            stack.append(integer(result,"result",-1_000_000,1_000_000))
        else:
            raise ValueError("invalid opcode or stack")
    if len(stack)!=1:
        raise ValueError("invalid terminal stack")
    return stack[0]


def run_package(manifest,approved_digest,service):
    """An operator-pinned package can reference a built-in, read-only dry-run skill."""
    if not isinstance(manifest,dict) or set(manifest)!={"name","version","license","entry","rights"}:
        raise ValueError("invalid skill manifest")
    actual=sha256(canonical(manifest).encode()).hexdigest()
    if not isinstance(approved_digest,str) or not approved_digest.isascii() or not hmac.compare_digest(actual,approved_digest):
        raise PermissionError("package changed")
    if (manifest["entry"]!="rollback-plan" or manifest["rights"]!=["plan:read"] or manifest["license"]!="MIT"
            or not all(isinstance(v,str) and v for v in (manifest["name"],manifest["version"]))):
        raise PermissionError("package exceeds policy")
    if not isinstance(service,str) or not service.isascii() or not service.isalnum() or len(service)>30:
        raise ValueError("invalid service")
    return invoke("Plan a rollback for "+service,skills=True,mcp=False,a2a=False)
