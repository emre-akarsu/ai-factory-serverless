"""Shared local procurement rules for the operator UI and scoped MCP adapter."""
from contextlib import closing
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time

SUPPLIERS = {
    "alder": {"name": "Alder Electrical", "trade": "Electrical", "unit_pence": 18400, "days": 4},
    "north": {"name": "Northline Services", "trade": "Electrical", "unit_pence": 19600, "days": 2},
    "vale": {"name": "Vale Works", "trade": "Electrical", "unit_pence": 17750, "days": 7},
}
READ = {"search_suppliers": (), "get_status": ("rfq_id",), "compare_quotes": ("rfq_id",)}
WRITES = {"create_rfq_draft": ("supplier", "units"), "edit_rfq_draft": ("rfq_id", "supplier", "units"),
          "request_po_approval": ("rfq_id",)}
HUMAN = {"inbox": (), "issue_grant": ("cap_pence","allow_review"), "revoke_grant": (), "return_to_draft": ("rfq_id",)}
SCHEMA = """
CREATE TABLE IF NOT EXISTS rfq_items(id TEXT PRIMARY KEY, owner TEXT, supplier TEXT, units INTEGER,
 status TEXT, approval TEXT);
CREATE TABLE IF NOT EXISTS rfq_grants(owner TEXT PRIMARY KEY, token_hash TEXT UNIQUE, client TEXT, cap INTEGER, allow_review INTEGER);
CREATE TABLE IF NOT EXISTS rfq_replays(owner TEXT, actor TEXT, key TEXT, digest TEXT, result TEXT, PRIMARY KEY(owner,actor,key));
CREATE TABLE IF NOT EXISTS rfq_log(seq INTEGER PRIMARY KEY, owner TEXT, actor TEXT, action TEXT, digest TEXT,
 outcome TEXT, object_id TEXT, approval TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS rfq_retired(token_hash TEXT PRIMARY KEY, owner TEXT, client TEXT);
CREATE TABLE IF NOT EXISTS rfq_signer(key BLOB);
"""
class Fault(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Procurement:
    def __init__(self, database):
        self.database = str(database)

    def call(self, *, owner=None, credential=None, action, args, key=None):
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            actor = "human"
            agent = credential is not None
            grant = None
            if agent:
                grant = db.execute("SELECT * FROM rfq_grants WHERE token_hash=?", (digest(credential),)).fetchone()
                if not grant:
                    retired = db.execute("SELECT owner,client FROM rfq_retired WHERE token_hash=?",(digest(credential),)).fetchone()
                    if retired:
                        name = action if isinstance(action,str) and action in (READ | WRITES | HUMAN) else "unknown"
                        db.execute("INSERT INTO rfq_log(owner,actor,action,digest,outcome,at) VALUES(?,?,?,?,?,?)",
                                   (*retired,name,digest(encoded([action,args])),"revoked",int(time.time())))
                        db.commit()
                    raise Fault(401, "Assistant grant is invalid or revoked.")
                owner, actor = grant["owner"], grant["client"]
            if not owner:
                raise Fault(401, "Authentication required.")
            valid_name = isinstance(action, str) and action in (READ | WRITES | HUMAN)
            fingerprint = digest(encoded([action, args]))
            result = {}
            error = None
            try:
                if not valid_name or (agent and action in HUMAN):
                    raise Fault(403, "This operation is unavailable to this caller.")
                by_approval = action == "get_status" and isinstance(args,dict) and set(args) == {"approval_id"}
                if not by_approval and (not isinstance(args, dict) or set(args) != set((READ | WRITES | HUMAN)[action])):
                    raise Fault(400, "Unexpected arguments.")
                if agent and db.execute("SELECT count(*) FROM rfq_log WHERE owner=? AND actor=? AND at>?",
                                         (owner, actor, int(time.time())-60)).fetchone()[0] >= 60:
                    raise Fault(429, "Assistant call limit reached.")
                replayable = action in WRITES or action in ("revoke_grant","return_to_draft")
                if replayable and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,96}",key)):
                    raise Fault(400, "A valid idempotency key is required.")
                previous = db.execute("SELECT digest,result FROM rfq_replays WHERE owner=? AND actor=? AND key=?",
                                      (owner,actor,key)).fetchone() if replayable else None
                if previous:
                    if previous["digest"] != fingerprint:
                        raise Fault(409, "This key belongs to a different request.")
                    result = json.loads(previous["result"])
                else:
                    result = self._apply(db,owner,grant,action,args)
                    if replayable:
                        db.execute("INSERT INTO rfq_replays VALUES (?,?,?,?,?)",(owner,actor,key,fingerprint,encoded(result)))
                outcome = "replay" if previous else "ok"
            except Fault as exc:
                error = exc
                outcome = "denied"
            object_id = result.get("rfq_id")
            if not object_id and isinstance(args,dict) and re.fullmatch(r"rfq_[0-9a-f]{16}",str(args.get("rfq_id",""))):
                object_id = args["rfq_id"]
            db.execute("INSERT INTO rfq_log(owner,actor,action,digest,outcome,object_id,approval,at) VALUES(?,?,?,?,?,?,?,?)",
                       (owner,actor,action if valid_name else "unknown",fingerprint,outcome,object_id,result.get("approval_id"),int(time.time())))
            db.commit()
            if error:
                raise error
            return result

    def _apply(self, db, owner, grant, action, args):
        if action == "search_suppliers":
            return {"suppliers": SUPPLIERS}
        if action == "issue_grant":
            cap = args["cap_pence"]
            if type(cap) is not int or not 1 <= cap <= 100000000:
                raise Fault(400, "Enter a positive proposal limit up to £1,000,000.")
            if type(args["allow_review"]) is not bool:
                raise Fault(400,"Choose whether the grant permits requesting review.")
            token = secrets.token_urlsafe(32)
            client = "stdio-" + secrets.token_hex(5)
            self._retire(db,owner)
            db.execute("INSERT OR REPLACE INTO rfq_grants VALUES (?,?,?,?,?)",(owner,digest(token),client,cap,args["allow_review"]))
            return {"grant":token,"client":client}
        if action == "revoke_grant":
            self._retire(db,owner)
            return {"revoked":True}
        if action == "inbox":
            rows = db.execute("SELECT * FROM rfq_items WHERE owner=? ORDER BY rowid DESC",(owner,))
            items = [self._view(db,owner,row) for row in rows.fetchall()]
            log = db.execute("SELECT actor,action,outcome,object_id,approval,at FROM rfq_log WHERE owner=? AND action!='inbox' ORDER BY seq DESC LIMIT 60",(owner,))
            current = db.execute("SELECT client, cap, allow_review FROM rfq_grants WHERE owner=?",(owner,)).fetchone()
            return {"items":items,"events":[dict(x) for x in log],"assistant":dict(current) if current else None,
                    "suppliers":SUPPLIERS}
        if action in ("create_rfq_draft","edit_rfq_draft"):
            supplier, units = args["supplier"], args["units"]
            if not isinstance(supplier,str) or supplier not in SUPPLIERS or type(units) is not int or not 1 <= units <= 999:
                raise Fault(400, "Choose a listed supplier and 1–999 units.")
            self._limit(grant,supplier,units)
        if action == "create_rfq_draft":
            rid = "rfq_" + secrets.token_hex(8)
            db.execute("INSERT INTO rfq_items VALUES (?,?,?,?,?,NULL)",(rid,owner,supplier,units,"Draft"))
        elif action == "get_status" and "approval_id" in args:
            aid = args["approval_id"]
            if not isinstance(aid,str) or not re.fullmatch(r"ap_[0-9a-f]{16}",aid):
                raise Fault(400,"Invalid approval ID.")
            match = db.execute("SELECT id FROM rfq_items WHERE owner=? AND approval=?",(owner,aid)).fetchone()
            if not match:
                raise Fault(404,"Approval unavailable.")
            rid = match["id"]
        else:
            rid = args["rfq_id"]
            if not isinstance(rid,str) or not re.fullmatch(r"rfq_[0-9a-f]{16}",rid):
                raise Fault(400, "Invalid RFQ ID.")
        row = db.execute("SELECT * FROM rfq_items WHERE id=? AND owner=?",(rid,owner)).fetchone()
        if not row:
            raise Fault(404, "RFQ unavailable.")
        if action == "edit_rfq_draft":
            if row["status"] != "Draft":
                raise Fault(409, "Return this request to draft before editing.")
            db.execute("UPDATE rfq_items SET supplier=?,units=? WHERE id=?",(supplier,units,rid))
        if action == "request_po_approval":
            if grant and not grant["allow_review"]:
                raise Fault(403,"Assistant grant lacks approval-request permission.")
            if row["status"] != "Draft":
                raise Fault(409,"This request is already in review.")
            self._limit(grant,row["supplier"],row["units"])
            db.execute("UPDATE rfq_items SET status='In review', approval=? WHERE id=?",("ap_"+secrets.token_hex(8),rid))
        if action == "return_to_draft":
            if row["status"] != "In review":
                raise Fault(409,"Only a pending review can be returned.")
            db.execute("UPDATE rfq_items SET status='Draft', approval=NULL WHERE id=?",(rid,))
        row = db.execute("SELECT * FROM rfq_items WHERE id=?",(rid,)).fetchone()
        result = self._view(db,owner,row)
        if action == "compare_quotes":
            result["quotes"] = [{"supplier":s["name"],"total_pence":s["unit_pence"]*row["units"],"days":s["days"]} for s in SUPPLIERS.values()]
        return result

    @staticmethod
    def _retire(db,owner):
        db.execute("INSERT OR IGNORE INTO rfq_retired SELECT token_hash,owner,client FROM rfq_grants WHERE owner=?",(owner,))
        db.execute("DELETE FROM rfq_grants WHERE owner=?",(owner,))

    @staticmethod
    def _limit(grant,supplier,units):
        if grant and SUPPLIERS[supplier]["unit_pence"]*units > grant["cap"]:
            raise Fault(403,"This proposal exceeds the assistant limit.")

    @staticmethod
    def _view(db,owner,row):
        key = db.execute("SELECT key FROM rfq_signer LIMIT 1").fetchone()
        if not key:
            secret = secrets.token_bytes(32)
            db.execute("INSERT INTO rfq_signer VALUES (?)",(secret,))
        else:
            secret = key[0]
        signature = hmac.digest(secret, encoded([owner,row["id"]]).encode(),"sha256").hex()
        return {"rfq_id":row["id"],"supplier":row["supplier"],"units":row["units"],"status":row["status"],
                "total_pence":SUPPLIERS[row["supplier"]]["unit_pence"]*row["units"],"approval_id":row["approval"],
                "view":"/rfq#"+row["id"]+"."+signature}


def forget_scope(db, tenant, app, user):
    owner = encoded({"tenant":tenant,"app":app,"user":user})
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'rfq_%'")}
    for table in ("rfq_items","rfq_grants","rfq_retired","rfq_replays","rfq_log"):
        if table in tables:
            db.execute(f"DELETE FROM {table} WHERE owner=?", (owner,))
