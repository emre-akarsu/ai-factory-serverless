"""Local, synthetic execution cases for capability IDs 1 through 14."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns
from unittest.mock import patch

from client import Client, recovery_review
from connector_worker import Worker
import dataops
from factory.engine import Engine, Features
from factory.web import Service
from benchmarks.profile_meter import finish_panel
from lab_control import ControlPlane, run_team


def _case(name, given, expected, action, *, baseline=None, comparison=None):
    start = perf_counter_ns()
    try:
        actual = action()
    except (ValueError, LookupError, PermissionError, sqlite3.IntegrityError) as error:
        actual = {"error": type(error).__name__}
    elapsed = (perf_counter_ns() - start) / 1e6
    row = dict(name=name, input=given, expected=expected, actual=actual, passed=actual == expected,
               duration_ms=round(elapsed, 4))
    if baseline is not None:
        alternative = _case(name, given, expected, baseline)
        row["baseline"] = {"actual": alternative["actual"], "passed": alternative["passed"],
                           "duration_ms": alternative["duration_ms"], "method": comparison}
    return row


def _panel(identifier, implementation, method, limits, *cases):
    finish_panel(identifier)
    return dict(id=identifier, implementation=implementation, method=method, limitations=limits, cases=list(cases))


def _error(cls):
    return {"error": cls.__name__}


def run():
    with TemporaryDirectory() as temporary:
        return list(_run(Path(temporary)))


def _run(folder):
    clock = [1000]
    cp = ControlPlane(folder / "control.sqlite", os.urandom(32), clock=lambda: clock[0])
    scope, neighbor = ("tulip", "support"), ("iris", "support")
    owner, reviewer = "operator", "supervisor"
    for tenant, region in ((scope[0], "eu"), (neighbor[0], "us")):
        for app in ["support", *(f"mobile-{index}" for index in range(10))]:
            cp.register((tenant, app), owner, region)
    app_ids = ["support", *(f"mobile-{index}" for index in range(10))]
    def flat_registry():
        flat = {}
        for region in ("eu", "us"):
            for app in app_ids:
                flat[app] = region
        return [flat[app] for tenant in ("tulip", "iris") for app in app_ids]
    yield _panel(1, "lab_control.ControlPlane.register/registration",
                 "Register eleven app names under each of two tenants and look them up by both scope dimensions.",
                 "Operator-supplied identity. Region is placement metadata; physical residency is untested.",
                 _case("Portfolio registry", "11 app IDs × 2 tenants; query the recorded regions",
                       ["eu"]*11 + ["us"]*11,
                       lambda: [cp.registration((tenant, app))["region"] for tenant in ("tulip", "iris")
                                for app in app_ids], baseline=flat_registry,
                       comparison="Register the same 22 records in an app-name-only map and repeat the lookups."),
                 _case("Unknown tenant", ["missing", "support"], _error(LookupError),
                       lambda: cp.registration(("missing", "support"))))

    cp.create_case(scope, "case-1", owner, reviewer, "Wrong regional answer", 30)
    cp.create_case(scope, "case-unmanaged", owner, reviewer, "Wrong regional answer", 30)
    def unresolved():
        record = cp.case(scope, "case-unmanaged")
        return [record["status"], record["remedy"]]
    def resolve():
        cp.advance_case(scope, "case-1", reviewer, "approved", "Correct the scoped record")
        cp.advance_case(scope, "case-1", owner, "resolved")
        record = cp.case(scope, "case-1")
        return [record["status"], record["remedy"]]
    yield _panel(2, "lab_control.ControlPlane.create_case/advance_case/case",
                 "Create, assign, approve and resolve a scoped support case with a persisted remedy.",
                 "Local two-actor case lifecycle; support desk notifications and external CRM are outside this trial.",
                 _case("Resolve with reviewed remedy", "Wrong regional answer → supervisor approval → owner resolution",
                       ["resolved","Correct the scoped record"], resolve, baseline=unresolved,
                       comparison="Create the same case in a separate record and omit the review/resolution transitions."),
                 _case("Same case ID in a different tenant", [*neighbor, "case-1"], _error(LookupError),
                       lambda: cp.case(neighbor, "case-1")))

    token = "synthetic-local-test-credential"
    with patch.dict(os.environ, {"FACTORY_PRINCIPALS_FILE": "", "FACTORY_MANIFEST": ""}):
        svc = Service(folder / "service.sqlite", token, "tulip", "support")
    headers = {"authorization": [("Bearer " + token).encode()]}
    def dispatch(value):
        status, _, body = svc.dispatch("/v1/ask", json.dumps(value).encode(), headers)
        contents = json.loads(body)
        return [status, isinstance(contents.get("answer"), str), contents.get("citations", [])]
    extra_field = {"prompt": "What is my region?", "tenant": "iris"}
    yield _panel(3, "factory.web.Service.dispatch; client.Client",
                 "Send valid and invalid request objects through the authenticated service dispatcher and check the public response fields.",
                 "In-process HTTP contract exercise; native mobile SDK generation and remote network behavior are outside the fixture.",
                 _case("Valid v1 contract", {"prompt":"What is the Atlas recovery window?"}, [200,True,["atlas"]],
                       lambda: dispatch({"prompt":"What is the Atlas recovery window?"})),
                 _case("Unrecognized scope field", {"prompt":"What is my region?", "tenant":"iris"},
                       [400,False,[]], lambda: dispatch({"prompt":"What is my region?", "tenant":"iris"})),
                 _case("Insecure remote SDK origin", "http://fixture.invalid", _error(ValueError),
                       lambda: Client("http://fixture.invalid",token)),
                 _case("Schema rejection versus JSON parsing", extra_field, False,
                       lambda: dispatch(extra_field)[0] == 200,
                       baseline=lambda: isinstance(json.loads(json.dumps(extra_field))["prompt"], str),
                       comparison="Parse the same bytes as JSON and check only that the prompt is a string."))

    manifest = lambda version, rag: {"version": version, "features": {"rag": rag}}
    first = cp.publish(scope, owner, manifest("v1", True))
    second = cp.publish(scope, owner, manifest("v2", False))
    stale = cp.publish(scope, owner, manifest("retired", True))
    cp.retire(scope, owner, stale)
    yield _panel(4, "lab_control.ControlPlane.publish/manifest/retire",
                 "Round-trip a signed immutable manifest with a scope-bound HMAC, then exercise retirement and scope boundaries.",
                 "Shared-secret HMAC for a trusted local catalog. External signing infrastructure and key rotation are untested.",
                 _case("Verify and read release", manifest("v1",True), manifest("v1",True),
                       lambda: cp.manifest(scope, first)),
                 _case("Retired digest", {"version":"retired"}, _error(ValueError), lambda: cp.manifest(scope, stale),
                       baseline=lambda: {stale: manifest("retired", True)}[stale],
                       comparison="Keep the release in an ordinary digest-to-manifest map with no lifecycle state."),
                 _case("Other tenant's digest", {"scope":neighbor,"version":"v1"}, _error(LookupError),
                       lambda: cp.manifest(neighbor, first)))

    engine = Engine(folder / "runtime.sqlite")
    cp.route(scope, owner, first, expected=None)
    neighbor_first = cp.publish(neighbor, owner, manifest("v1", True))
    cp.route(neighbor, owner, neighbor_first, expected=None)
    query = "What is the Atlas recovery window?"
    def change_version():
        observed = [cp.ask(scope, owner, query, engine)["citations"]]
        cp.route(scope, owner, second, expected=first)
        observed.extend([cp.ask(scope, owner, query, engine)["citations"],
                         cp.ask(neighbor, owner, query, engine)["citations"]])
        cp.route(scope, owner, first, expected=second)
        observed.append(cp.ask(scope, owner, query, engine)["citations"])
        return observed
    def fixed_release():
        return [engine.ask(query, tenant=tenant, app=app, user=owner)["citations"]
                for tenant, app in [scope, scope, neighbor, scope]]
    yield _panel(5, "lab_control.ControlPlane.route/ask; factory.engine.Engine.ask",
                 "Query the actual engine before rollout, after disabling retrieval, in another tenant, and after rollback.",
                 "One local serving process. Queue schema compatibility and multi-region propagation are unmeasured.",
                 _case("Canary and rollback", {"prompt":query,"policy":"tulip v1 → v2 → v1; iris stays on v1"},
                       [["atlas"],[],["atlas"],["atlas"]], change_version, baseline=fixed_release,
                       comparison="Run all four requests with the fixed default retrieval configuration."),
                 _case("Concurrent stale writer", "Promote v2 while incorrectly expecting v2 to already be active",
                       _error(ValueError), lambda: cp.route(scope,owner,second,expected=second)))

    cp.offer(scope,owner,"research-pass",150,60)
    def purchase():
        args = (scope,"order-7","alex","research-pass",150)
        return [cp.fulfill(*args),cp.fulfill(*args),cp.entitled(scope,"alex","research-pass"),
                cp.refund(scope,owner,"order-7"),cp.entitled(scope,"alex","research-pass"),cp.fulfill(*args)]
    def purchase_without_expiry():
        paid = set()
        paid.add((scope, "alex", "research-pass"))
        return (scope, "alex", "research-pass") in paid
    def expire():
        cp.fulfill(scope,"order-8","alex","research-pass",150)
        clock[0] += 60
        return cp.entitled(scope,"alex","research-pass")
    yield _panel(6,"lab_control.ControlPlane.offer/fulfill/entitled/refund",
                 "Record a synthetic purchase, replay the same order, refund it and check entitlement at its expiry boundary.",
                 "No actual checkout, money movement, seller tax or provider callback. Amounts are integer synthetic USD cents.",
                 _case("Replay and refund", "150 cents, alex, order-7, term 60s; repeat; refund; repeat",
                       ["fulfilled","duplicate",True,True,False,"refunded"],purchase),
                 _case("Reject price mismatch", "Submit 149 cents for a 150-cent offer",_error(ValueError),
                       lambda:cp.fulfill(scope,"order-9","alex","research-pass",149)),
                 _case("Expiry boundary", "Read order-8 exactly 60s after fulfillment",False,expire, baseline=purchase_without_expiry,
                       comparison="Track the purchase in a permanent paid-member set and query the same buyer."))

    store, _ = dataops.initialize(folder / "migrate.sqlite")
    def mixed_version():
        dataops.migrate(store,1)
        with store._transaction() as db:
            db.execute("INSERT INTO dataops_streams(tenant,app,subject,stream,cursor) VALUES ('t','a','s','before',1)")
        dataops.migrate(store,2)
        with store._transaction() as db:
            db.execute("INSERT INTO dataops_streams(tenant,app,subject,stream,cursor) VALUES ('t','a','s','after',2)")
            return [list(row) for row in db.execute("SELECT stream,last_event_hash FROM dataops_streams ORDER BY cursor")]
    from benchmarks.dataops_cases import scenarios
    ddl_root = folder / "ddl-comparison"
    ddl_root.mkdir()
    ddl = next(scenarios(ddl_root))
    migration_control = {"name": "Fail midway through DDL", "input": ddl["inputs"], "expected": ddl["expected"],
                         "actual": ddl["enabled"], "passed": ddl["enabled_pass"],
                         "baseline": {"actual": ddl["reduced"], "passed": ddl["reduced_pass"],
                                      "method": ddl["reduced_implementation"]}}
    yield _panel(7,"dataops.initialize/migrate",
                 "Execute additive DDL against populated SQLite and issue an old-client insert after upgrading.",
                 "Small local tables; no production traffic, distributed shards or timed large-scale backfill.",
                 _case("Mixed writer versions","v1 insert → migrate v2 → insert using v1 fields",
                       [["before",""],["after",""]],mixed_version),
                 _case("Reject destructive downgrade", "Migrate v2 database to v1",_error(ValueError),
                       lambda:dataops.migrate(store,1)), migration_control)

    disputed = "What is the Comet retention period?"
    yield _panel(8,"factory.engine.Engine.ask; client.recovery_review",
                 "Execute the disputed policy question with and without its evidence-verification pass.",
                 "Read-only bounded task. This fixture counts verification outcomes; it does not measure an LLM's reasoning ability.",
                 _case("Verified conflicting sources",disputed,True,
                       lambda:"needs-review" in engine.ask(disputed)["trace"],
                       baseline=lambda:"needs-review" in engine.ask(disputed,features=replace(Features(),loop=False))["trace"],
                       comparison="Ask the same question with the evidence-verification pass disabled."),
                 _case("Verification ablated",{"prompt":disputed,"loop":False},False,
                       lambda:"needs-review" in engine.ask(disputed,features=replace(Features(),loop=False))["trace"]))

    from benchmarks.platform_cases import _trials
    platform_dir = folder / "effects"
    platform_dir.mkdir()
    platform = {trial["id"]:trial for trial in _trials(platform_dir)}
    def project(trial):
        return {"name":trial["component"],"input":trial["inputs"],"expected":trial["expected"],
                "actual":trial["enabled"],"passed":trial["enabled_pass"],
                "baseline":{"actual":trial["reduced"],"passed":trial["reduced_pass"],"method":trial["baseline"]}}
    yield _panel(9,"factory.control.Control.approve/run_next; benchmarks.platform_cases",
                 "Compare reopened transactional jobs with volatile work and a deliberately auto-approved alternative.",
                 "Process restart on a single host; distributed leases and an external broker are untested.",
                 project(platform["reopen-approved-queue"]),project(platform["no-unapproved-effect"]))
    yield _panel(10,"factory.control.Control.run_next/receipt; benchmarks.platform_cases",
                 "Interrupt the local write between its effect and receipt. Restart and replay the same request.",
                 "Local CRM transaction; no external recipient or WAN acknowledgment is involved.",
                 project(platform["recover-mid-effect-and-replay"]),project(platform["reject-changed-stage"]))

    now=[100]
    worker = Worker(folder/"scheduler.sqlite",(*scope,owner),clock=lambda:now[0])
    grant=worker.grant("northstar",40)
    worker.enqueue("pilot-review",grant,"northstar","pilot",110)
    def due():
        now[0]=110
        raw="local-fake-secret-for-this-disposable-run"
        with patch.dict(os.environ, {"FACTORY_CRM_PREVIEW_SECRET":raw,
                "FACTORY_CRM_PREVIEW_ACCEPT_SHA256":hashlib.sha256(raw.encode()).hexdigest()}):
            return [r["status"] for r in worker.drain()]
    from benchmarks.connector_cases import evaluate
    timer = next(row for row in evaluate()["cases"] if row["case"] == "timer")
    timer_control = {"name": "Scheduled versus immediate delivery", "input": timer["input"], "expected": timer["expected"],
                     "actual": timer["enabled"], "passed": timer["enabled_pass"],
                     "baseline": {"actual": timer["reduced"], "passed": timer["reduced_pass"], "method": timer["reduced_behavior"]}}
    yield _panel(11,"connector_worker.Worker.enqueue/drain",
                 "Advance a controlled UTC clock across a due time and poll the scoped queue again after completion.",
                 "One-shot local scheduler with a synthetic connector. A cloud wake-up and real calendar recurrence are unmeasured.",
                 _case("Before due time",{"now":100,"due":110},[],worker.drain),
                 _case("At due time",{"now":110,"due":110},["previewed"],due),
                 _case("Already delivered",{"now":110,"repeat":True},[],worker.drain),timer_control)

    tasks={"duration":[],"owner":[],"summary":["duration","owner"]}
    def team(workers=2):
        overlap=Barrier(workers,timeout=5)
        def execute(name,deps):
            if name=="summary":
                return sorted(set(deps["owner"]+deps["duration"]))
            overlap.wait()
            prompt=query if name=="duration" else "Who owns Orion?"
            return engine.ask(prompt)["citations"]
        return run_team(tasks,execute,workers=workers,budget=3)["summary"]
    def no_dispatch(*_):
        raise AssertionError("malformed plan dispatched work")
    yield _panel(12,"lab_control.run_team; factory.engine.Engine.ask",
                 "Two worker threads rendezvous at a barrier before answering independent questions. A third task joins their citations.",
                 "Single-process DAG of trusted read-only functions. This measures correctness and concurrent admission, not speedup or distributed durability.",
                 _case("Concurrent fan-out and join",{"tasks":tasks,"prompts":[query,"Who owns Orion?"]},
                       ["atlas","orion","tamsin"],team, baseline=lambda: team(workers=1),
                       comparison="Execute the same three tasks and evidence join serially with the identical task-count budget."),
                 _case("Budget stops dispatch",{"tasks":tasks,"budget":2},_error(ValueError),
                       lambda:run_team(tasks,no_dispatch,budget=2)),
                 _case("Cycle stops dispatch",{"a":["b"],"b":["a"]},_error(ValueError),
                       lambda:run_team({"a":["b"],"b":["a"]},no_dispatch,budget=2)))

    cp.create_case(scope,"handoff",owner,reviewer,"Uncertain reply",10)
    cp.create_case(scope,"late",owner,reviewer,"Delayed evidence",10)
    cp.create_case(scope,"long-review",owner,reviewer,"Delayed evidence",60)
    def resume():
        cp.advance_case(scope,"handoff",reviewer,"approved","Reviewed handbook receipt")
        return cp.advance_case(scope,"handoff",owner,"resolved")
    def late():
        clock[0]+=10
        return cp.advance_case(scope,"late",reviewer,"approved","Delayed")
    yield _panel(13,"lab_control.ControlPlane.create_case/advance_case",
                 "Pause a request, reject the requester's self-approval, then resume after the assigned person reviews it.",
                 "Actors are supplied by a trusted local adapter. No external review notification or escalation SLA.",
                 _case("Separate reviewer required","Requester attempts approval",_error(PermissionError),
                       lambda:cp.advance_case(scope,"handoff",owner,"approved","Self review")),
                 _case("Approved resumption","Supervisor approves → requester completes","resolved",resume),
                 _case("Expired handoff","Supervisor acts exactly at expiry",_error(ValueError),late,
                       baseline=lambda:cp.advance_case(scope,"long-review",reviewer,"approved","Delayed"),
                       comparison="Assign the same case at the same time with a 60-second review window instead of ten."))

    def recovery(service,owner_service,calls):
        result=recovery_review(engine,service,owner_service,max_calls=calls)
        return [result["status"],len(result["steps"])]
    def unchecked_recovery():
        responses = [engine.ask("What is the Quasar recovery window?"), engine.ask("Who owns Orion?")]
        return ["complete" if all(response["answer"] for response in responses) else "needs_review", len(responses)]
    yield _panel(14,"client.recovery_review; factory.engine.Engine.ask",
                 "Execute a two-subgoal recovery contract and grade each step from its returned evidence independently of the text generator.",
                 "One manually specified recovery objective with deterministic checks. No unrestricted planner or external judge.",
                 _case("Complete evidence",{"duration":"Atlas","owner":"Orion","budget":2},
                       ["complete",2],lambda:recovery("Atlas","Orion",2)),
                 _case("Budget exhausted",{"duration":"Atlas","owner":"Orion","budget":1},
                       ["budget_exhausted",1],lambda:recovery("Atlas","Orion",1)),
                 _case("Unknown service",{"duration":"Quasar","owner":"Orion","budget":2},
                       ["needs_review",1],lambda:recovery("Quasar","Orion",2), baseline=unchecked_recovery,
                       comparison="Issue both subgoal prompts and check only for a nonempty answer, without evaluating evidence."))
    engine.close()
    svc.engine.close()
    store.close()
