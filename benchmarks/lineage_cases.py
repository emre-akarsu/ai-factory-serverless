"""Compare source-resolved local GraphRAG and text retrieval on a versioned fixture."""
import argparse
from dataclasses import asdict, replace
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from factory.lineage import Citation, LineageGraph

NORTH = ("north", "mobile", "alex")
SOUTH = ("south", "mobile", "alex")
SHEETS = {
    "deploy-017": "Mise à jour — α\r\nAurora depends on Atlas.\r\n",
    "directory-4": "Ops index\nAtlas is maintained by Léa.\n",
    "duty-24": "Escalation schedule\nLéa pages Jun.\n",
    "network-6": "Orchid depends on Aurora.\n",
    "glossary-1": "Aurora service window and dependency maintenance procedures.\n",
    "glossary-2": "Aurora alerts and escalation contacts.\n",
    "glossary-3": "Aurora service maintenance and staff schedules.\n",
    "glossary-4": "Aurora maintenance records and response playbook.\n",
}
OTHER = {"deploy-017": SHEETS["deploy-017"], "directory-4": "Atlas is maintained by Mira.\n"}
D = ("depends", "out")
O = ("owner", "out")
C = ("contact", "out")
R = ("depends", "in")
# Independent answer key. Each supporting row explicitly names its document and fact.
F1 = ("deploy-017", "Aurora depends on Atlas.", "Aurora", "Atlas")
F2 = ("directory-4", "Atlas is maintained by Léa.", "Atlas", "Léa")
F3 = ("duty-24", "Léa pages Jun.", "Léa", "Jun")
F4 = ("network-6", "Orchid depends on Aurora.", "Aurora", "Orchid")
F5 = ("directory-4", "Atlas is maintained by Bo.", "Atlas", "Bo")
F6 = ("directory-4", "Atlas is maintained by Mira.", "Atlas", "Mira")


def scenario(key, prompt, anchor, steps, status, answer=None, facts=(), *, scope=NORTH, change=None):
    return dict(id=key, prompt=prompt, scope=scope, anchor=anchor, steps=steps,
                status=status, answer=answer, facts=facts, change=change)


def scenarios():
    return [
        scenario("direct", "What does Aurora depend on?", "Aurora", [D], "answered", "Atlas", [F1]),
        scenario("reverse", "Which system depends on Aurora?", "Aurora", [R], "answered", "Orchid", [F4]),
        scenario("two-hop", "Who maintains the dependency of Aurora?", "Aurora", [D,O], "answered", "Léa", [F1,F2]),
        scenario("three-hop", "For an Aurora service escalation, who gets paged by its dependency maintainer?",
                 "Aurora", [D,O,C], "answered", "Jun", [F1,F2,F3]),
        scenario("wrong-direction", "What does Atlas depend on?", "Atlas", [D], "no_evidence"),
        scenario("new-revision", "Who maintains Atlas since the handbook update?", "Atlas", [O], "answered", "Bo",
                 [F5], change=("directory-4", "Revised\nAtlas is maintained by Bo.\n")),
        scenario("withdrawn", "Who maintains Atlas after the directory was withdrawn?", "Atlas", [O],
                 "no_evidence", change=("directory-4", None)),
        scenario("disagreement", "Who currently maintains Atlas?", "Atlas", [O], "conflict",
                 change=("memo-9", "Atlas is maintained by Bo.\n")),
        scenario("tenant", "Who maintains Atlas in the southern mobile workspace?", "Atlas", [O],
                 "answered", "Mira", [F6], scope=SOUTH),
        scenario("app-isolation", "Who maintains Atlas in the console app?", "Atlas", [O],
                 "no_evidence", scope=("north","console","alex")),
        scenario("subject-isolation", "Who maintains Atlas in Pat's private library?", "Atlas", [O],
                 "no_evidence", scope=("north","mobile","pat")),
        scenario("unanswerable", "Who maintains the unrelated Zephyr database?", "Zephyr", [O], "no_evidence"),
        scenario("cycle", "Trace two Aurora dependencies without revisiting a service.", "Aurora", [D,D],
                 "cycle", facts=[F1], change=("loop-7", "Atlas depends on Aurora.\n")),
        scenario("duplicate-support", "What does Aurora depend on when two records agree?", "Aurora", [D],
                 "answered", "Atlas", [F1], change=("mirror-9", "Aurora depends on Atlas.\n")),
    ]


def setup(change=None):
    graph = LineageGraph()
    sources = {NORTH: dict(SHEETS), SOUTH: dict(OTHER)}
    if change:
        document, replacement = change
        if replacement is None:
            del sources[NORTH][document]
        else:
            sources[NORTH][document] = replacement
    for scope, seed in ((NORTH, SHEETS), (SOUTH, OTHER)):
        for name, text in seed.items():
            graph.put(scope, name, text.encode())
    if change:
        if change[1] is None:
            graph.delete(NORTH, change[0])
        else:
            graph.put(NORTH, change[0], change[1].encode())
    return graph, sources


def expected_path(spec, sources):
    def cited(fact, step):
        doc, quote, start, end = fact
        relation, direction = step
        raw = sources[spec["scope"]][doc].encode()
        fragment = quote.encode()
        offset = raw.index(fragment)
        return {"from": start, "to": end, "relation": relation, "direction": direction,
                     "citation": {"scope": spec["scope"], "document": doc, "revision": sha256(raw).hexdigest(),
                                  "start": offset, "end": offset + len(fragment), "quote": quote}}
    path = [cited(fact, step) for fact, step in zip(spec["facts"], spec["steps"])]
    blockers = []
    if spec["id"] == "disagreement":
        blockers = [cited(("memo-9", "Atlas is maintained by Bo.", "Atlas", "Bo"), O), cited(F2, O)]
    if spec["id"] == "cycle":
        blockers = [cited(("loop-7", "Atlas depends on Aurora.", "Atlas", "Aurora"), D)]
    return {"status": spec["status"], "answer": spec["answer"], "path": path, "blocking_evidence": blockers}


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[ceil(fraction * len(ordered)) - 1]



def column_cases(samples):
    from factory.lineage import ColumnLedger
    inputs = {"raw.orders": b"orders_count=50\r\namount_cents=12500\r\n",
              "raw.refunds": b"refund_cents=700\n", "raw.fees": b"fee_cents=100\n"}
    gross = "raw.orders.amount_cents"
    refund = "raw.refunds.refund_cents"
    output = "mart.daily.net_cents"
    other = "mart.daily.post_fee_cents"
    job = "net-sales@v3"
    other_job = "post-fee@v1"
    ledger = ColumnLedger()
    for dataset, raw in inputs.items():
        ledger.publish(NORTH, dataset, raw)
    ledger.subtract(NORTH, job, output, gross, refund)
    ledger.subtract(NORTH, other_job, other, gross, "raw.fees.fee_cents")
    # Independent references from fixture bytes, rather than from the runtime's lookup.
    def parent(name, raw, quote):
        dataset, _, _column = name.rpartition(".")
        pos = raw.index(quote.encode())
        return {"column":name,"citation":{"scope":NORTH,"document":dataset,"revision":sha256(raw).hexdigest(),
                "start":pos,"end":pos+len(quote.encode()),"quote":quote}}
    original_parents = [parent(gross, inputs["raw.orders"], "amount_cents=12500"),
                        parent(refund, inputs["raw.refunds"], "refund_cents=700")]
    def receipt(value, parents, stale=(), job_revision=job):
        return {"status":"stale" if stale else "current", "job":job_revision,"operation":"subtract","output":output,
                "value":value,"parents":parents,"stale":list(stale)}
    rows = []
    totals = {"column": [], "control": []}
    def measure(name, prompt, change, expected, enabled, reduced, method, scope=NORTH):
        options = {"column":enabled, "control":reduced}
        arms = {}
        for i in range(samples):
            for arm in (("column","control") if i % 2 == 0 else ("control","column")):
                start = perf_counter_ns()
                actual = options[arm]()
                elapsed = (perf_counter_ns()-start)/1e6
                totals[arm].append(elapsed)
                record = arms.setdefault(arm, {"latency_ms":[],"actual":actual})
                record["latency_ms"].append(round(elapsed, 6))
                if record["actual"] != actual:
                    raise AssertionError("Nondeterministic column result")
        cmp = arms["control"]
        rows.append({"name":name, "input":{"prompt":prompt,"scope":scope,"changes":change},
                     "expected":expected,"actual":arms["column"]["actual"],"passed":arms["column"]["actual"]==expected,
                     "detail":{"latency_ms":arms["column"]["latency_ms"]},
                     "baseline":dict(cmp,method=method,passed=cmp["actual"]==expected)})
    def up(scope=NORTH, verify=True):
        return ledger.upstream(scope, output, check_revision=verify)
    cache = "Read the previously computed value and its dependencies without validating current source revisions."
    table = "List consumer outputs for any input from the queried dataset; ignore the column name."
    both = [{"output":output,"job":job},{"output":other,"job":other_job}]
    measure("column-net", "What produced the net revenue metric and which exact fields were subtracted?",
            "Run net-sales@v3 with 12500 gross cents and 700 refunded cents.", receipt(11800,original_parents),
            up, lambda:up(verify=False), cache)
    for key, query, target, expected in [
        ("column-fanout", "Which metrics read the raw order amount?", gross, both),
        ("column-unrelated", "Which metrics would a change to raw.orders.orders_count affect?", "raw.orders.orders_count", []),
        ("column-refund-impact", "Which exact metric reads the refund adjustment?", refund, [both[0]]),
    ]:
        measure(key, query, "Two successful jobs share only the gross amount column.", expected,
                lambda:ledger.downstream(NORTH,target),lambda:ledger.downstream(NORTH,target,dataset_only=True),table)
    measure("column-tenant", "Show net revenue lineage for a separate mobile tenant.", "No jobs in south.",
            {"status":"missing"}, lambda:up(SOUTH),lambda:up(SOUTH,False),cache,SOUTH)
    renamed = b"orders_count=50\r\ngross_cents=12500\r\n"
    ledger.publish(NORTH,"raw.orders",renamed)
    measure("column-rename", "Can the old net metric be served after amount_cents was renamed to gross_cents?",
            renamed.decode(), receipt(None,original_parents,[gross]),up,lambda:up(verify=False),cache)
    corrected = b"refund_cents=900\n"
    ledger.publish(NORTH,"raw.refunds",corrected)
    new_gross = "raw.orders.gross_cents"
    ledger.subtract(NORTH,"net-sales@v4",output,new_gross,refund)
    latest = [parent(new_gross,renamed,"gross_cents=12500"),parent(refund,corrected,"refund_cents=900")]
    measure("column-rerun", "What does the corrected net metric cite after explicit rerun?",
            "Bind gross_cents; refund correction to 900 cents; rerun.", receipt(11600,latest,job_revision="net-sales@v4"),
            up,lambda:up(verify=False),cache)
    ledger.publish(NORTH,"raw.refunds",b"event_count=5\n")
    measure("column-drop", "Is net revenue still current after dropping its refund source column?",
            "raw.refunds now has only event_count.",receipt(None,latest,[refund],job_revision="net-sales@v4"),up,lambda:up(verify=False),cache)
    return rows, totals, {k:v.decode() for k,v in inputs.items()}


def run(samples=11):
    if not 1 <= samples <= 1000:
        raise ValueError("samples must be 1..1000")
    cases = []
    timings = {"graph": [], "text": []}
    for spec in scenarios():
        graph, sources = setup(spec["change"])
        expected = expected_path(spec, sources)
        acceptable = [expected]
        if spec["id"] == "duplicate-support":
            alternative = ("mirror-9", *F1[1:])
            acceptable.append(expected_path(dict(spec, facts=[alternative]), sources))
        arms = {}
        for arm in timings:
            arms[arm] = {"latency_ms": []}
        for repeat in range(samples):
            order = ("graph","text") if repeat % 2 == 0 else ("text","graph")
            for arm in order:
                start = perf_counter_ns()
                result = graph.query(spec["scope"], spec["prompt"], spec["anchor"], spec["steps"],
                                     text_only=arm == "text")
                duration = (perf_counter_ns() - start) / 1e6
                timings[arm].append(duration)
                record = arms[arm]
                record["latency_ms"].append(round(duration, 6))
                actual = {k: result[k] for k in expected}
                if "actual" in record and record["actual"] != actual:
                    raise AssertionError("Nondeterministic path in repeated query")
                record.update(actual=actual, passed=actual in acceptable,
                              candidate_documents=result["candidate_documents"],
                              candidate_source_bytes=result["candidate_source_bytes"],
                              cited_bytes=result["cited_bytes"], generative_model_calls=0)
        active, comparator = arms["graph"], arms["text"]
        comparator["method"] = "Text-only candidate retrieval; identical directed proof and byte validation."
        cases.append({"name":spec["id"], "input":{k:spec[k] for k in ("prompt","anchor","steps","scope","change")},
                      "expected":expected, "acceptable_alternatives":acceptable[1:], "actual":active["actual"], "passed":active["passed"], "baseline":comparator,
                      "detail":{k:v for k,v in active.items() if k not in ("actual","passed")}})

    # Capture a real citation, then change the reference or its live source before resolving it.
    replay_cases = [
        ("old-revision", "Resolve the saved quote after updating its source.", "replace", False),
        ("deleted-citation", "Resolve the saved quote after deleting its source.", "delete", False),
        ("tenant-replay", "Resolve a north quote in the south workspace with identical document bytes.", "tenant", False),
        ("wrong-span", "Resolve the saved quote with a one-byte offset error.", "shift", False),
        ("intact-citation", "Resolve the unmodified saved UTF-8 source span.", "intact", True),
    ]
    for name, prompt, mutation, expected in replay_cases:
        graph, _ = setup()
        capture = graph.query(NORTH, "What does Aurora depend on?", "Aurora", [D])["path"][0]["citation"]
        ref = Citation(**capture)
        scope = NORTH
        if mutation == "replace":
            graph.put(scope, ref.document, ("Reissued\n" + SHEETS[ref.document]).encode())
        elif mutation == "delete":
            graph.delete(scope, ref.document)
        elif mutation == "tenant":
            scope = SOUTH
        elif mutation == "shift":
            ref = replace(ref, start=ref.start + 1)
        actual = graph.resolve(scope, ref) is not None
        # Conventional unversioned doc-ID-and-quote membership, scoped to the requested tenant.
        source = (SHEETS if scope == NORTH else OTHER).get(ref.document)
        if mutation == "replace":
            source = "Reissued\n" + source
        if mutation == "delete":
            source = None
        basic = source is not None and ref.quote in source
        cases.append({"name":name, "input":{"prompt":prompt, "requested_scope":scope, "reference":asdict(ref),
                      "mutation":mutation}, "expected":expected,"actual":actual,"passed":actual == expected,
                      "baseline":{"method":"Look up the current document ID and check for its quote substring.",
                                  "actual":basic,"passed":basic == expected}})
    columns, column_timings, source_tables = column_cases(samples)
    cases.extend(columns)
    timings.update(column_timings)
    graph_hits = sum(c["passed"] for c in cases)
    text_hits = sum(c["baseline"]["passed"] for c in cases)
    return {
        "method": f"Replay independent typed path and UTF-8 byte-span answer keys on synthetic mobile operations sheets. "
                  f"Each of {len(scenarios())} path inputs runs {samples} times per arm, alternating order; fixture setup is outside the timer. "
                  "Eight accounting column queries exercise an actual subtraction over scoped source snapshots, its two parents, downstream consumers and stale-schema checks. Five additional citation-lifecycle cases compare the resolver with scoped document/quote lookup. "
                  "A path passes only when its status, answer, evidence for conflicts/cycles and every source revision, "
                  "direction, offset and quote match an admissible proof. Two independently valid records are accepted for duplicate support.",
        "limits": "Small hand-authored singular-answer fact grammar and caller-supplied plan. Same evidence parser in both arms. "
                  "Text ranking returns at most four documents. Graph mode scans the authorized in-memory index. "
                  "Candidate bytes count source size, not model context. One-host warm query times exclude index build, persistence, "
                  "network, identity authentication and deployment. Column tests cover single-period integer snapshot arithmetic and explicitly instrumented jobs. General SQL inference, external warehouse logs, row-level sharing, joins and currency conversion are outside the measurement.  No external model or provider billing was exercised.",
        "fixture":{"column_sources":source_tables,"north":SHEETS,"south":OTHER,"changes":"Each query starts from fresh scoped sources."},
        "findings":[
            {"cases":["column-net","column-rerun","column-drop"],"finding":"net-sales@v3 subtracts 700 from 12500 cents. A renamed input prevents serving the stale value, and binding the renamed column and corrected 900-cent refund produces 11600. Removing the refund column then invalidates this second revision."},
            {"cases":["direct","reverse","three-hop"],"finding":"The scoped index resolves the three-hop escalation path to Jun and the reverse dependency to Orchid. The text arm matches the reverse path. Its top-four shortlist omits required evidence for the escalation path."},
            {"cases":["new-revision","disagreement","withdrawn"],"finding":"A replacement changes the answer; simultaneous conflicting current sources and withdrawn evidence produce no answer."},
            {"cases":["tenant-replay","old-revision","wrong-span"],"finding":"Document ID and repeated quote text alone do not establish scope, current revision or byte position."}],
        "anti_patterns":[
            {"case":"column-unrelated","pattern":"Treat every field in a source table as an input to every dependent metric.","observable":"The dataset-only comparator reports two consumers of orders_count; neither recorded job read that field."},
            {"case":"column-rename","pattern":"Serve a cached numeric metric after its bound input is renamed.","observable":"The unverified receipt returns 11800 cents after its amount_cents source column disappears."},
            {"case":"wrong-direction","pattern":"Treat dependency edges as undirected.","observable":"An incoming link to Atlas cannot answer an outgoing-dependency query."},
            {"case":"cycle","pattern":"Repeat nodes to satisfy a requested hop count.","observable":"The walker returns a cycle status without an endpoint answer."},
            {"case":"disagreement","pattern":"Choose the first active owner when sources disagree.","observable":"The singular-answer API abstains on conflicting owners."},
            {"case":"old-revision","pattern":"Resolve old evidence with current document ID plus substring.","observable":"The unversioned comparator accepts the identical quote in a different revision."}],
        "usage":{"generative_model_calls":0,"provider_requests":0,"observed_provider_bill":None,
                 "assumptions":"Local Python execution only. There are no token, GPU or network charges in this experiment. Host compute and storage cost are unpriced."},
        "metrics":[{"label":"Graph, resolver and column expectation matches","value":graph_hits,"unit":"cases"},
                   {"label":"Comparison expectation matches","value":text_hits,"unit":"cases"},
                   *({"label":f"{arm} warm end-to-end query p{n}","value":round(value,6),"unit":"ms"}
                     for arm, values in timings.items() for n,value in ((50,median(values)),(95,percentile(values,.95)))),
                   {"label":"Timed queries across all arms","value":sum(len(v) for v in timings.values()),"unit":"queries"},
                   {"label":"Generative model invocations","value":0,"unit":"calls"}],
        "cases":cases,
    }


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,default=Path("results"))
    p.add_argument("--samples",type=int,default=11)
    args=p.parse_args()
    report=run(args.samples)
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/"lineage-cases.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(f"GraphRAG {sum(c['passed'] for c in report['cases'])}/{len(report['cases'])} expectations met.")
    raise SystemExit(int(not all(c["passed"] for c in report["cases"])))
