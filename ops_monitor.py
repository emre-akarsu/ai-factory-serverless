"""Local aggregate monitoring for the operator. Run with --help for CLI usage."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sqlite3
import stat


FLOOR = 40
COMPONENTS = frozenset("rag graph vector memory cache guardrails skills mcp a2a loop explain decision".split())
COUNTS = {"labeled", "correct", "paired", "mismatch", "reference_calls", "serving_calls"}
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS scans(
  end INTEGER PRIMARY KEY, baseline_end INTEGER NOT NULL, period INTEGER NOT NULL, report TEXT NOT NULL, input_digest TEXT NOT NULL, reference_counts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents(
  id INTEGER PRIMARY KEY, end INTEGER NOT NULL REFERENCES scans(end), metric TEXT NOT NULL,
  transition TEXT NOT NULL CHECK(transition IN ('opened','recovered')), UNIQUE(end,metric)
);
"""
for _table in ("scans", "incidents"):
    for _operation in ("UPDATE", "DELETE"):
        DB_SCHEMA += (f"CREATE TRIGGER IF NOT EXISTS { _table }_{_operation} BEFORE {_operation} ON {_table} "
                      "BEGIN SELECT RAISE(ABORT,'append only'); END;")


def ratio_band(k, n, z=1.95996398454):
    """Wilson score interval; supported only for independent binary observations."""
    if type(k) is not int or type(n) is not int or not 0 <= k <= n or n < 1:
        raise ValueError("invalid binomial counts")
    p = k / n
    z2 = z*z
    mid = (p + z2/(2*n))/(1+z2/n)
    radius = z*math.sqrt(p*(1-p)/n + z2/(4*n*n))/(1+z2/n)
    return max(0.0, mid-radius), min(1.0, mid+radius)


def indicator(metric, current, threshold, *, reference=None, two_sided=False):
    k, n = current
    out = {"metric":metric, "threshold":threshold, "status":"insufficient"}
    if n < FLOOR or (reference is not None and reference[1] < FLOOR):
        return out
    if reference is None:
        lo, hi = ratio_band(k, n)
        effect = k / n
    else:
        # A pair of 97.5% Wilson intervals gives approximately >=95% joint coverage.
        k0, n0 = reference
        lo1, hi1 = ratio_band(k, n, 2.2414027276)
        lo0, hi0 = ratio_band(k0, n0, 2.2414027276)
        lo, hi = lo1-hi0, hi1-lo0
        effect = k/n - k0/n0
        if two_sided:
            effect = abs(effect)
            lo, hi = (0.0 if lo <= 0 <= hi else min(abs(lo), abs(hi)), max(abs(lo), abs(hi)))
        out["reference_n"] = n0
    status = "alert" if lo > threshold else ("normal" if hi <= threshold else "uncertain")
    return dict(out, status=status, n=n, effect=round(effect,4), interval=[round(lo,4),round(hi,4)])


def audit_counts(db, begin, end):
    # No selection of principals, free text, or full JSON payload. Only aggregate counts leave SQLite.
    clauses = [
        ("slow", "json_type(details,'$.latency_ms') IN ('integer','real') AND json_extract(details,'$.latency_ms')>=0",
         "json_extract(details,'$.latency_ms') > 1000"),
        ("miss", "json_type(details,'$.cache_hit') IN ('true','false')", "NOT json_extract(details,'$.cache_hit')"),
        ("block", "json_type(details,'$.blocked') IN ('true','false')", "json_extract(details,'$.blocked')"),
    ]
    columns = []
    for _, has, event in clauses:
        columns.extend([f"count(*) FILTER (WHERE {has} AND {event})", f"count(*) FILTER (WHERE {has})"])
    sql = ("SELECT " + ", ".join(columns) + " FROM audit_log "
           "WHERE time>=? AND time<? AND event='ask' AND json_valid(details)")
    with closing(sqlite3.connect(Path(db).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        row=conn.execute(sql,(begin,end)).fetchone()
    return {name:(row[i*2],row[i*2+1]) for i,(name,_,_) in enumerate(clauses)}


def safe_labels(data, end):
    if data is None:
        return {}
    if not isinstance(data,dict) or set(data)!={"window_end","components"} or data["window_end"]!=end:
        raise ValueError("label file must match the current window and aggregate schema")
    values=data["components"]
    if not isinstance(values,dict) or set(values)-COMPONENTS:
        raise ValueError("invalid component codes")
    for counts in values.values():
        if not isinstance(counts,dict) or set(counts) - {"sampling"} != COUNTS:
            raise ValueError("unexpected label fields")
        if any(type(v) is not int or not 0<=v<=1_000_000_000 for v in (counts[k] for k in COUNTS)):
            raise ValueError("counts must be nonnegative bounded integers")
        if counts.get("sampling", "unspecified") not in ("representative", "complaints", "unspecified"):
            raise ValueError("invalid label sampling mode")
        if counts["correct"]>counts["labeled"] or counts["mismatch"]>counts["paired"]:
            raise ValueError("inconsistent label counts")
    return values


def observations(audit_db, baseline_end, end, period, labels, *, baseline_counts=None):
    if (type(period) is not int or period<1 or type(end) is not int or
        type(baseline_end) is not int or end-period<baseline_end):
        raise ValueError("baseline and serving windows must be disjoint and equal in duration")
    values = safe_labels(labels,end)
    base = baseline_counts if baseline_counts is not None else audit_counts(audit_db,baseline_end-period,baseline_end)
    live = audit_counts(audit_db,end-period,end)
    rows = [
        indicator("latency.over_1s", live["slow"], .10),
        indicator("cache.miss_increase", live["miss"], .20, reference=base["miss"]),
        indicator("policy.block_increase", live["block"], .20, reference=base["block"]),
    ]
    base_total = sum(v["reference_calls"] for v in values.values())
    live_total = sum(v["serving_calls"] for v in values.values())
    for name in sorted(COMPONENTS):
        counts=values.get(name, dict.fromkeys(COUNTS,0))
        quality = indicator(name+".error", (counts["labeled"]-counts["correct"],counts["labeled"]), .20)
        if counts.get("sampling") == "complaints":
            quality = {"metric": name+".error", "status": "insufficient", "threshold": .20,
                       "reason": "Complaint-selected labels cannot estimate the population error rate.",
                       "next_step": "Collect a representative sample."}
        elif quality["status"] == "uncertain":
            quality["next_step"] = "Collect more representative labels in a predeclared follow-up window."
        rows.extend([
            quality,
            indicator(name+".paired_mismatch",(counts["mismatch"],counts["paired"]),.10),
            indicator(name+".mix_shift",(counts["serving_calls"],live_total),.20,
                      reference=(counts["reference_calls"],base_total),two_sided=True)
            if set(values)==COMPONENTS else {"metric":name+".mix_shift","threshold":.20,"status":"insufficient"},
        ])
    return rows


def _db(path):
    p=Path(path)
    p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd = os.open(p, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError("operator ledger must be a private regular file (mode 0600)")
    finally:
        os.close(fd)
    return sqlite3.connect(p,timeout=20)


def scan(audit_db, ledger_db, baseline_end, end, period, labels=None):
    """Commit the window and transitions atomically. Exact retries reuse recorded evidence."""
    if Path(audit_db).resolve()==Path(ledger_db).resolve():
        raise ValueError("use a separate operator ledger")
    validated=safe_labels(labels,end)
    input_digest=sha256(json.dumps(validated,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with closing(_db(ledger_db)) as conn, conn:
        conn.executescript(DB_SCHEMA)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        saved=conn.execute("SELECT baseline_end,period,report,input_digest FROM scans WHERE end=?",(end,)).fetchone()
        if saved:
            if saved[:2]!=(baseline_end,period) or saved[3]!=input_digest:
                raise ValueError("window configuration conflict")
            return json.loads(saved[2])
        last=conn.execute("SELECT end,baseline_end,period,report,reference_counts FROM scans ORDER BY end DESC LIMIT 1").fetchone()
        if last and (last[1:3]!=(baseline_end,period) or end-period<last[0]):
            raise ValueError("operator ledger requires a fixed baseline, period and nonoverlapping new windows")
        if last:
            frozen = json.loads(last[4])
        else:
            initial = audit_counts(audit_db, baseline_end-period, baseline_end)
            frozen = {key: pair if pair[1] >= FLOOR else (0, 0) for key, pair in initial.items()}
        rows = observations(audit_db, baseline_end, end, period, labels, baseline_counts=frozen)
        previous={i["metric"]:i["status"] for i in json.loads(last[3])["observations"]} if last else {}
        transitions=[]
        active={m for m,t in conn.execute("SELECT i.metric,i.transition FROM incidents i JOIN "
                   "(SELECT metric,max(id) id FROM incidents GROUP BY metric) latest ON i.id=latest.id") if t=="opened"}
        for row in rows:
            metric,status=row["metric"],row["status"]
            if metric not in active and status=="alert":
                transitions.append({"metric":metric,"transition":"opened"})
                active.add(metric)
            elif metric in active and status=="normal" and previous.get(metric)=="normal" and last[0]==end-period:
                transitions.append({"metric":metric,"transition":"recovered"})
                active.remove(metric)
        report = {"window_end":end,"period_seconds":period,"baseline_end":baseline_end,
                  "observations":rows,"transitions":transitions,"open":sorted(active)}
        conn.execute("INSERT INTO scans VALUES(?,?,?,?,?,?)",
                     (end, baseline_end, period, json.dumps(report, sort_keys=True), input_digest, json.dumps(frozen)))
        conn.executemany("INSERT INTO incidents(end,metric,transition) VALUES(?,?,?)",
                         [(end,t["metric"],t["transition"]) for t in transitions])
    return report


def retirement(evidence):
    fields={"window_days","observed_calls","active_routes","credentials_revoked","retention_resolved","restore_verified","egress_inventory_complete"}
    if not isinstance(evidence,dict) or set(evidence)!=fields:
        raise ValueError("unknown or missing retirement evidence")
    for key in ("window_days","observed_calls","active_routes"):
        if type(evidence[key]) is not int or evidence[key]<0:
            raise ValueError("invalid evidence counts")
    for key in fields-{"window_days","observed_calls","active_routes"}:
        if type(evidence[key]) is not bool:
            raise ValueError("expected documented boolean controls")
    checks = {
        **evidence,
        "window_days": evidence["window_days"] >= 7,
        "observed_calls": evidence["observed_calls"] == 0,
        "active_routes": evidence["active_routes"] == 0,
    }
    gaps = sorted(key for key in fields if not checks[key])
    digest=sha256(json.dumps(evidence,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"status":"hold" if gaps else "ready_for_owner_review","gaps":gaps,"evidence_sha256":digest}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest="command",required=True)
    cmd=commands.add_parser("scan",help="inspect one aggregate serving window")
    for flag in ("audit-db","ledger-db"):
        cmd.add_argument("--"+flag,type=Path,required=True)
    for flag in ("baseline-end","end","period"):
        cmd.add_argument("--"+flag,type=int,required=True,help="UTC Unix seconds")
    cmd.add_argument("--labels",type=Path,help="sanitized aggregate counts JSON")
    cmd=commands.add_parser("retirement",help="assess local operator evidence before retiring a provider")
    cmd.add_argument("--evidence",required=True,type=Path)
    args=parser.parse_args()
    if args.command=="retirement":
        result=retirement(json.loads(args.evidence.read_text()))
    else:
        labels=json.loads(args.labels.read_text()) if args.labels else None
        result=scan(args.audit_db,args.ledger_db,args.baseline_end,args.end,args.period,labels)
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__=="__main__":
    main()
