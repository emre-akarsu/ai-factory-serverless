"""Run local capability experiments for knowledge, retrieval and release science."""
from pathlib import Path
import tempfile

from benchmarks import learning_cases, library_cases
from benchmarks.run import execute, score
from dataops import initialize, sync
from factory.engine import Engine, Features
from factory.library import Library, hybrid_search
from factory.store import Store
from benchmarks.profile_meter import finish_panel
from lab_knowledge import (
    Fact, IndexReleases, VisualLibrary, experiment_arm, historical_neighbors,
    parse_passages, select_retrieval_policy,
)
from ops_monitor import indicator


SCOPE = ("sandbox", "docs", "reader")


def case(name, inputs, expected, actual, **more):
    if "baseline" in more:
        observed = more["baseline"]
        more["baseline"] = {"actual": observed, "passed": observed == expected,
                            "method": more.pop("baseline_label")}
    return {"name": name, "input": inputs, "expected": expected, "actual": actual,
            "passed": actual == expected, **more}


def panel(capability, implementation, method, limitations, cases):
    finish_panel(capability)
    return {"id": capability, "implementation": implementation, "method": method,
            "limitations": limitations, "cases": list(cases)}


def sync_panel(root):
    db = root / "connector.sqlite"
    store, library = initialize(db)
    add = {"seq": 1, "op": "upsert", "id": "guide", "text": "Mercury release guide"}
    delete = {"seq": 2, "op": "delete", "id": "guide"}
    cases = []
    for name, events, expected in [
        ("Receive first event", [add], {"cursor": 1, "applied": 1}),
        ("Replay first event", [add], {"cursor": 1, "applied": 0}),
    ]:
        cases.append(case(name, events, expected, sync(db, *SCOPE, "wiki", events)))
    untouched_store, untouched_library = initialize(root / "without-sync.sqlite")
    rows = lambda lib: [doc["text"] for doc in lib.snapshot(*SCOPE)["documents"]]
    cases.append(case("Materialize connector evidence", [add], [add["text"]], rows(library),
                      baseline=rows(untouched_library), baseline_label="Change feed disabled"))
    untouched_store.close()
    try:
        result = sync(db, *SCOPE, "wiki", [dict(delete, seq=3)])
    except ValueError as exc:
        result = str(exc)
    cases.append(case("Reject missing sequence", [dict(delete, seq=3)], "incremental stream has a gap", result))
    sync(db, *SCOPE, "wiki", [delete])
    cases.append(case("Propagate a deletion", [delete], [], library.snapshot(*SCOPE)["documents"]))
    store.close()
    return panel(27, "dataops.sync", "Apply an ordered change batch to a disposable SQLite library, replay it, skip a sequence and delete the source.", "Local source events only. No external vendor, network lag or distributed CDC stream.", cases)


def lineage_panel():
    raw = "Résumé\r\n\nRotor service window.\n".encode()
    chunks = parse_passages("handbook.txt", raw, permitted=True)
    p = chunks[-1]
    try:
        parse_passages("handbook.txt", raw, permitted=False)
        denied = False
    except PermissionError:
        denied = True
    char_offset = raw.decode().index(p.text)
    naive_span = raw[char_offset:char_offset + len(p.text)].decode()
    return panel(28, "lab_knowledge.parse_passages", "Parse UTF-8 into source lines, then independently slice original bytes at the returned offsets.", "Caller supplies the source's indexing permission. Supports bounded UTF-8 only.", [
        case("Unicode byte span", raw.decode(), "Rotor service window.", raw[p.start:p.end].decode(),
             baseline=naive_span, baseline_label="Character positions used as byte offsets"),
        case("Line number after blank and CRLF", raw.decode(), 3, p.line),
        case("Declined indexing rights", {"source": "handbook.txt", "permitted": False}, True, denied),
    ])


def freshness_panel(root):
    db = root / "freshness.sqlite"
    now = [0]
    store = Store(db)
    lib = Library(store, clock=lambda: now[0])
    command = "Add document release: Rotor service window."
    lib.invoke(*SCOPE, command)
    store.close()
    store = Store(db)
    lib = Library(store, clock=lambda: now[0])
    result = []
    unexpired_snapshot = [doc["id"] for doc in lib.snapshot(*SCOPE)["documents"]]
    for sec, expected in [(0, ["private:release"]), (30*86400-1, ["private:release"]), (30*86400, [])]:
        now[0] = sec
        hits = [doc["id"] for doc in lib.snapshot(*SCOPE)["documents"]]
        result.append(case(f"Read at second {sec}", {"history": [command, "reopen SQLite"], "age_seconds": sec}, expected, hits,
                           baseline=unexpired_snapshot, baseline_label="Frozen snapshot without expiry"))
    store.close()
    return panel(29, "factory.library.Library", "Persist one private record, reopen its database, and advance the library clock across its 30-day expiry.", "Logical eligibility and on-access cleanup on a single host. No unattended retention sweeper is measured.", result)


def rank_panel():
    result = library_cases.evaluate()
    return panel(30, "factory.library.hybrid_search", "Compare top-1 retrieval and abstention against independently specified IDs on a fixed paraphrase fixture.", "The tiny English corpus uses manually curated synonyms. Individual queries are quality observations. The sample cannot estimate production accuracy.", [
        case(f"Rank query {index}", row["prompt"], row["expected"], row["hybrid"],
             baseline=row["lexical"], baseline_label="Lexical only", gate=False)
        for index, row in enumerate(result["cases"], 1)
    ])


def temporal_panel():
    facts = [Fact("Orion", "owner", "Ari", 0, 10, 1), Fact("Orion", "owner", "Bo", 10, 20, 8),
             Fact("Orion", "owner", "Cam", 10, 20, 15)]
    latest_owner = {}
    for fact in sorted(facts, key=lambda fact: fact.recorded_at):
        latest_owner[fact.source, fact.relation] = [fact.target]
    rows = []
    for day, known, expected in ((2, 0, []), (9, 9, ["Ari"]), (10, 10, ["Bo"]),
                                 (10, 16, ["Cam"]), (20, 20, [])):
        observed = historical_neighbors(facts, "Orion", "owner", valid_at=day, known_at=known)
        rows.append(case(f"Owner on day {day}, observed by day {known}",
                         {"subject": "Orion", "relation": "owner", "valid_at": day, "known_at": known,
                          "assertions": [vars(f) for f in facts]}, expected, observed,
                         baseline=latest_owner.get(("Orion", "owner"), []), baseline_label="Latest-value graph"))
    return panel(31, "lab_knowledge.historical_neighbors", "Traverse directed owner edges at a business time and a separate observation cutoff, including one retrospective correction.", "Integer ticks and single-hop edges on an already authorized graph. No distributed entity resolution.", rows)


def tile_image(color, tile):
    pixel = {"red": bytes((220, 10, 20)), "green": bytes((12, 212, 14))}[color]
    neutral = bytes((80, 80, 80))
    return b"P6\n4 4\n255\n" + b"".join(pixel if (x//2, y//2) == tile else neutral
                                           for y in range(4) for x in range(4))


def visual_panel():
    library = VisualLibrary()
    spec = [("east", "red", (1, 0)), ("west", "red", (0, 1)), ("north", "green", (0, 0))]
    for name, color, tile in spec:
        library.add(SCOPE, name, f"{name} panel", tile_image(color, tile), permitted=True)
    rows = []
    for prompt, scope, expected in [
        ("red east panel", SCOPE, ["east", [2, 0, 4, 2]]),
        ("red west panel", SCOPE, ["west", [0, 2, 2, 4]]),
        ("green indicator", SCOPE, ["north", [0, 0, 2, 2]]),
        ("blue panel", SCOPE, None), ("red west panel", ("peer", "docs", "reader"), None),
    ]:
        hit = library.search(scope, prompt)
        observed = [hit["source"], hit["bounds"]] if hit else None
        tokens = set(prompt.split())
        caption_ranks = sorted(((-len(tokens.intersection({name, "panel"})), name) for name, _, _ in spec))
        caption_only = [caption_ranks[0][1], None] if scope == SCOPE and caption_ranks[0][0] < 0 else None
        rows.append(case(f"{prompt} ({scope[0]})", {"scope": scope, "query": prompt, "raster_tiles": spec},
                         expected, observed, baseline=caption_only, baseline_label="Caption-only lookup (no pixel bounds)", source_sha256=hit["sha256"] if hit else None))
    return panel(32, "lab_knowledge.VisualLibrary", "Decode 4×4 RGB rasters, select a dominant-color quadrant and break equal-color ties using source captions. Check half-open pixel bounds.", "Synthetic indicator images and a three-color vocabulary. This measures region grounding and scope, not open-domain vision.", rows)


def memory_cache_panels(root):
    engine = Engine(root / "assistant.sqlite")
    def ask(prompt, user="reader", features=Features()):
        return engine.ask(prompt, tenant="sandbox", app="docs", user=user, features=features)
    command = "Remember my region is Oslo"
    ask(command)
    question = "What is my region?"
    disabled = Features(memory=False)
    ask(command, features=disabled)
    baseline_recall = ask(question, features=disabled)["answer"]
    recalls = [(user, ask(question, user)["answer"]) for user in ("reader", "neighbor")]
    engine.forget(tenant="sandbox", app="docs", user="reader")
    after = ask(question)["answer"]
    memory = panel(33, "factory.engine.Engine.ask", "Write a scoped preference, read as its owner and a neighbor, then clear and read again.", "One explicitly saved preference; no automatic long-context summarization.", [
        case("Authorized recall", [command, question], "Your saved region is Oslo.", recalls[0][1],
             baseline=baseline_recall, baseline_label="Memory feature disabled"),
        case("Adjacent subject", {"history": command, "read_user": "neighbor", "query": question}, "I have no saved region for you.", recalls[1][1]),
        case("Read after erasure", ["forget subject", question], "I have no saved region for you.", after),
    ])
    prompt = "What is the Atlas recovery window?"
    rows = []
    for title, user, expected in [("Cold request", "reader", False), ("Warm request", "reader", True),
                                  ("Same prompt from another user", "neighbor", False)]:
        result = ask(prompt, user)
        uncached = ask(prompt, user, features=Features(cache=False))
        rows.append(case(title, {"prompt": prompt, "user": user}, expected, result["cached"], model_calls=result["model_calls"],
                         baseline=uncached["cached"], baseline_label="Cache feature disabled",
                         baseline_model_calls=uncached["model_calls"]))
    add = "Add document status: Changing source content revokes cached evidence."
    ask(add)
    rows.append(case("Read after corpus mutation", [add, prompt], False, ask(prompt)["cached"]))
    engine.close()
    cache = panel(34, "factory.engine.Engine.ask / factory.store.Store", "Repeat a handbook prompt under the same and a different subject, then mutate the source corpus.", "Single-process local storage. Hits and model-call counts are measured for this fixture.", rows)
    return memory, cache


def releases_panel(root):
    index = IndexReleases(root/"indexes.sqlite")
    old = index.stage([{"id":"original","text":"The duty desk is open."}], vector=False)
    new = index.stage([{"id":"replacement","text":"The duty desk is open."}], vector=True)
    single_index = [{"id": "original", "text": "The duty desk is open."}]
    single_index[:] = [{"id": "replacement", "text": "The duty desk is open."}]
    index.activate(old, expected=None)
    prompt = "duty desk"
    rows = [case("Staged index serves only shadow traffic", {"query":prompt, "revision":new}, "replacement", index.lookup(prompt, revision=new)),
            case("Incumbent remains active", {"query":prompt}, "original", index.lookup(prompt),
                 baseline=hybrid_search(prompt, single_index, (), graph=False, vector=True)[0]["id"],
                 baseline_label="Replace a single mutable index")]
    index.activate(new, expected=old)
    rows.append(case("Atomic promotion", {"expected_incumbent":old, "candidate":new}, "replacement", index.lookup(prompt)))
    try:
        index.activate(old, expected=old)
        conflict = False
    except ValueError:
        conflict = True
    rows.append(case("Reject stale updater", {"expected_incumbent":old, "actual_incumbent":new}, True, conflict))
    index.activate(old, expected=new)
    rows.append(case("Rollback to exact previous snapshot", {"active":old, "query":prompt}, "original", index.lookup(prompt)))
    return panel(35, "lab_knowledge.IndexReleases", "Stage and query immutable corpus/ranker snapshots; switch a transactional SQLite pointer and replay a stale update.", "Small offline corpora rebuilt per query. Does not quantify production indexing or vector backfill throughput.", rows)


def evaluation_panels(root):
    prompt = "Who owns Orion?"
    scenario = {"id":"owner","prompt":prompt,"checks":{"contains":["Tamsin"],"citation_includes":"tamsin"}}
    trials = execute([scenario], ["graph"], 1, 53)
    outcomes = {row["condition"]: row for row in trials}
    harness = panel(43, "benchmarks.run.execute", "Run one scenario against equal fresh stores under full and graph-ablated profiles.", "Deterministic fixture; execution order is seeded and remote model variability is excluded.", [
        case("Catch missing owner edge", {"prompt":prompt,"graph":False}, False, outcomes["without_graph"]["passed"],
             baseline=bool(outcomes["without_graph"]["measured"]["output"]["answer"]), baseline_label="Nonempty-answer smoke check"),
        case("Validate owner with graph enabled", {"prompt":prompt,"graph":True}, True, outcomes["full"]["passed"]),
    ])
    answer = outcomes["full"]["measured"]["output"]
    checks = {"contains":["Tamsin"], "citation_includes":"tamsin", "trace_includes":"verified"}
    judge = panel(44, "benchmarks.run.score", "Apply the outcome, citation and trajectory rubric to a genuine answer and two deliberately degraded copies.", "Human-authored fixture rubric; no blinded human or generative-model judge.", [
        case(name, {"prompt":prompt, "output":out, "checks":checks}, expected, not score(out, checks),
             baseline=not score(out, {"contains": checks["contains"]}), baseline_label="Judge answer text only")
        for name, out, expected in [("Cited and verified", answer, True), ("Suppress provenance", dict(answer, citations=[]), False),
                                    ("Suppress verification trace", dict(answer, trace=[]), False)]
    ])
    return harness, judge


def experiments_panel():
    assignment = lambda tenant, user, consent, pct: experiment_arm("pilot",tenant,user,consent=consent,rollout_percent=pct)
    first = assignment("sandbox", "reader", True, 50)
    return panel(45, "lab_knowledge.experiment_arm", "Bucket a tenant-scoped subject by stable hash and honor explicit opt-in before exposing the candidate.", "Allocation only. There is no live audience, conversion measurement or causal estimate.", [
        case("Repeat assignment", {"subject":"reader","eligible":True,"rollout":50}, first, assignment("sandbox","reader",True,50)),
        case("No consent", {"subject":"reader","eligible":False,"rollout":100}, "excluded", assignment("sandbox","reader",False,100)),
        case("Control-only window", {"rollout":0}, "control", assignment("sandbox","reader",True,0)),
        case("Full eligible rollout", {"rollout":100}, "candidate", assignment("sandbox","reader",True,100),
             baseline=assignment("sandbox","reader",True,0), baseline_label="Fixed incumbent assignment"),
    ])


def policy_panel():
    docs = [{"id":"retention","text":"Retention is thirty days."},{"id":"refund","text":"Reimbursement takes seven days."}]
    dev = [("May I get my money back?", "refund"), ("How long are logs kept?", "retention")]
    selected, scores = select_retrieval_policy(docs, dev)
    tie, counts = select_retrieval_policy(docs, [("reimbursement","refund")])
    query = "Can you return my money?"
    hits = hybrid_search(query, docs, (), graph=False, vector=selected == "hybrid")
    baseline_hits = hybrid_search(query, docs, (), graph=False, vector=False)
    return panel(46, "lab_knowledge.select_retrieval_policy", "Search two runnable retrieval policies on development labels, then evaluate a distinct paraphrase without reselection.", "One held-out query from a hand-authored concept family; no population-level quality or cost estimate.", [
        case("Choose ranking policy", {"development":dev}, "hybrid", selected, scores=scores),
        case("Fewer features on a development tie", [["reimbursement","refund"]], "lexical", tie, scores=counts),
        case("Apply selected policy to held-out query", query, "refund", hits[0]["id"] if hits else None,
             baseline=baseline_hits[0]["id"] if baseline_hits else None, baseline_label="Fixed lexical policy"),
    ])


def learning_panel():
    report = learning_cases.run()
    rows = [case("Promoted candidate on separate trial inputs", report["evaluation"], report["total"], report["with_correct"],
                 baseline=report["without_correct"], baseline_label="Incumbent correct"),
            case("Block unsafe candidate", report["regressive_feedback"], True, report["regressive_promotion_blocked"]),
            case("Restore incumbent quality", "Roll back promoted advisory model", report["without_correct"], report["after_rollback_correct"])]
    return panel(47, "factory.learning / benchmarks.learning_cases", "Train on six curated synthetic examples; score eight distinct cases through the serving engine, reject a regression, and roll back.", report["limits"], rows)


def monitor_panel():
    rows = []
    for name, inp, expected in [("Healthy paired replay", (0,100), "normal"), ("Serving skew", (47,100), "alert"),
                                ("Too few matching pairs", (4,6), "insufficient")]:
        result = indicator("decision.paired_mismatch", inp, 0.10)
        rows.append(case(name, {"mismatches":inp[0],"paired":inp[1],"threshold":0.1}, expected, result["status"],
                         baseline="alert" if inp[0] / inp[1] > 0.10 else "normal",
                         baseline_label="Point estimate without uncertainty or sample floor", confidence_interval=result.get("interval")))
    return panel(48, "ops_monitor.indicator", "Apply the production monitor's sample floor and Wilson interval to controlled reference/serving mismatch counts.", "Input counts are synthetic; this evaluates detection decisions, not live model drift.", rows)


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        return [sync_panel(root), lineage_panel(), freshness_panel(root), rank_panel(),
                temporal_panel(), visual_panel(), *memory_cache_panels(root), releases_panel(root),
                *evaluation_panels(root), experiments_panel(), policy_panel(), learning_panel(), monitor_panel()]
