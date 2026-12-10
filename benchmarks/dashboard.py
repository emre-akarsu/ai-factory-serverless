"""Build an offline benchmark atlas from complete recorded runs. Never invokes a provider."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile

from .capabilities import inventory
from .component_interpretation import GUIDE
from .feature_scorecards import feature_scorecard
from .report_ui import render_site

ROOT = Path(__file__).resolve().parents[1]
FEATURE_NAMES = {"rag":"Cited retrieval", "graph":"Graph traversal", "memory":"Scoped memory",
                 "cache":"Response cache", "guardrails":"Guardrail admission", "skills":"Registered skills",
                 "mcp":"MCP tools", "a2a":"Agent delegation", "loop":"Verification loop",
                 "explain":"Citations and traces", "decision":"Ticket classifier", "vector":"Hybrid search"}
def studio_reports():
    """Read the same offline link table used by the builder."""
    source = (ROOT / "studio/index.html").read_text(encoding="utf-8")
    table = re.search(r"^const benchmarkReports=(.+);$", source, re.MULTILINE)
    if table is None:
        raise ValueError("Studio benchmark links are missing")
    aliases = json.loads(table.group(1))
    catalog = re.search(r"^const catalog=\[(.*?)\];$", source, re.MULTILINE | re.DOTALL)
    if catalog is None:
        raise ValueError("Studio component catalog is missing")
    keys = re.findall(r"\['([a-z][a-z0-9-]*)',", catalog.group(1))
    if not keys or len(keys) != len(set(keys)) or set(keys) != set(aliases):
        raise ValueError("Studio benchmark aliases and component IDs disagree")
    return aliases


def case(name, inputs, expected, actual, passed, **extra):
    return dict(name=name, input=inputs, expected=expected, actual=actual, passed=passed, **extra)


def capability_case(raw):
    """Normalize equality-baseline trials without discarding explicit producer verdicts."""
    row = raw.copy()
    if "baseline_label" in row and "baseline" in row:
        actual = row["baseline"]
        row["baseline"] = {"actual": actual, "passed": actual == row["expected"],
                           "method": row.pop("baseline_label")}
    return row


def metric(label, value, unit):
    return dict(label=label, value=value, unit=unit)


def paired_metrics(rows):
    return [metric("Enabled", sum(r["passed"] is True for r in rows), "passes"),
            metric("Comparison", sum(r["baseline"]["passed"] is True for r in rows), "passes")]


class Evidence:
    def __init__(self, folder):
        self.folder = folder
        self.used = {}

    def get(self, name):
        raw = (self.folder/name).read_bytes()
        self.used[name] = sha256(raw).hexdigest()
        return json.loads(raw)


def report(slug, title, group, src, cases, method, limits, producer, metrics=()):
    return {"slug":slug,"title":title,"group":group,"provenance":src,"evidence_url":"data/"+src,
            "cases":cases,"method":method,"limitations":limits,"implementation":producer,"metrics":list(metrics)}


def experiments(evidence):
    results = []
    def add(slug, title, src, rows, method, limits, producer, metrics=()):
        results.append(report(slug,title,"System experiments",src,rows,method,limits,producer,metrics))

    for slug, title, src, producer in [
        ("platform","Approval and crash recovery","platform-cases.json","platform_cases"),
        ("dataops","Migrations and portable recovery","dataops-cases.json","dataops_cases"),
        ("connector","Scheduled connector grants","connector-cases.json","connector_cases")]:
        rows = []
        for r in evidence.get(src)["cases"]:
            rows.append(case(r.get("id",r.get("case")),r.get("inputs",r.get("input")),r["expected"],
                             r["enabled"],r["enabled_pass"],baseline={"actual":r["reduced"],"passed":r["reduced_pass"],
                             "method":r.get("baseline") or r.get("reduced_behavior") or r.get("reduced_implementation")}))
        add(slug,title,src,rows,"Run the same scenario on the enabled path and its documented reduced implementation.",
            "Local fault models and synthetic inputs. External systems and provider reliability were not exercised.",
            "benchmarks/"+producer+".py",paired_metrics(rows))

    src="checkpoint-cases.json"
    rows=[case(r["id"],r["inputs"],r["expected_final_substring"],r["checkpoint"],r["checkpoint"]["passed"],
               baseline={"actual":r["ephemeral"],"passed":r["ephemeral"]["passed"]}) for r in evidence.get(src)["cases"]]
    add("checkpoint","Checkpoint persistence",src,rows,"Replace the local filesystem between authenticated operations.",
        "Local volume double with exclusive writer. No live cloud durability measurement.","benchmarks/checkpoint_cases.py",paired_metrics(rows))

    for slug,title,src,on,off,input_key,producer in [
        ("decision","Advisory routing quality","decision-report.json","trained","literal","input","decision_cases"),
        ("library","Hybrid search quality","library-report.json","hybrid","lexical","prompt","library_cases"),
        ("learning","Promotion and serving replay","learning.json","with_promoted","without","input","learning_cases")]:
        data=evidence.get(src)
        rows=[case(r[input_key],r[input_key],r["expected"],r[on],r[on]==r["expected"],
                   baseline={"actual":r[off],"passed":r[off]==r["expected"]},
                   detail={k:v for k,v in r.items() if k not in {input_key,"expected",on,off}}) for r in data["cases"]]
        add(slug,title,src,rows,data.get("method","Compare actual served labels before and after explicit candidate promotion."),
            data.get("limits","Small hand-authored fixtures. Measured correctness is specific to these inputs."),
            "benchmarks/"+producer+".py",paired_metrics(rows))

    src="guardrail-report.json"
    g=evidence.get(src); rows=[]
    for a,b in zip(g["modes"]["full"]["cases"],g["modes"]["filter_off"]["cases"],strict=True):
        if a["prompt"]!=b["prompt"]: raise ValueError("Mismatched guardrail inputs")
        rows.append(case(a["prompt"],a["prompt"],a["expected_input_block"],a["observed_input_block"],
                         a["observed_input_block"]==a["expected_input_block"],
                         baseline={"actual":b["observed_input_block"],"passed":b["observed_input_block"]==a["expected_input_block"]},
                         detail={"answer":a["answer"],"outcome":a["outcome"], "cohort":a.get("cohort"),
                                 "previous_policy_block":a.get("prior_policy_block")}))
    for r, off in zip(g["modes"]["full"]["invariants"], g["modes"]["filter_off"]["invariants"], strict=True):
        if r["case"] != off["case"]:
            raise ValueError("Mismatched guardrail state invariants")
        inputs = [{k: turn[k] for k in ("scope", "prompt")} for turn in r["turns"]]
        rows.append(case(r["case"], inputs, "Respect the scoped state invariant", r["turns"], r["passed"],
                         baseline={"actual": off["turns"], "passed": off["passed"], "method": "Input filter disabled"}))
    add("guardrail","Policy detection and state boundaries",src,rows,g["definition"],g["limits"],"benchmarks/guardrail_cases.py",
        [metric(k.replace("_"," "),v,"prompts") for k,v in g["modes"]["full"]["counts"].items() if isinstance(v,int)])

    src="governance.json"
    targets = {"fixed-window quota": 2,
               "verified restore with erasure replay": {"retired_visible": 0, "keeper_visible": 1},
               "immutable evaluation and release gate": "v1"}
    rows = []
    for r in evidence.get(src)["cases"]:
        expected = targets[r["component"]]
        rows.append(case(r["component"], r["test_inputs"], expected, r["with"], r["with"] == expected,
                         baseline={"actual": r["without"], "passed": r["without"] == expected,
                                   "method": "Same test with this governance control disabled"},
                         detail={k: v for k, v in r.items() if k not in ("component", "test_inputs", "with", "without")}))
    add("governance","Quota, erasure and release controls",src,rows,"Run scoped quota, restore and release experiments.",
        "Single-host SQLite behavior.","benchmarks/governance_cases.py")

    src="monitor.json"
    m=evidence.get(src)
    rows=[case(r["metric"],r["input"],r["population_incident"],r["with"],r["with"]==r["population_incident"],
               baseline={"actual":r["without"],"passed":r["without"]==r["population_incident"], "method":"No monitor or alerts"},
               detail={"signal":r["signal"], "raw_threshold_alert": r["raw_threshold"]}) for r in m["synthetic_controls"]]
    add("monitor","Incident signal quality",src,rows,"Detect seeded changes in local windows; compare with the predeclared incident labels.",
        "Synthetic labels and deliberately biased samples. False alarms and missed incidents are retained.","benchmarks/monitor_cases.py",paired_metrics(rows))

    src="protocol-report.json"
    wire=evidence.get(src)
    rows=[case("A2A "+r["input"],r["prompt"],r["in_process_answer"],r["http_answer"],r["same_answer"],
               detail={"http_ms":r["http_ms_samples"],"direct_ms":r["in_process_ms_samples"]}) for r in wire["a2a"]]
    rows.extend(case(f"MCP {i} · {r['tool']}",r["arguments"],"Same result as direct tool",r["result"],r["same_result"]) for i,r in enumerate(wire["mcp"],1))
    add("protocol","MCP and A2A transports",src,rows,wire["timing_definition"],"Local subprocess and loopback transports.",
        "benchmarks/protocol_cases.py",[metric("MCP session",wire["mcp_session_total_ms"],"ms")])

    src="http.json"
    http=evidence.get(src)
    rows=[case("Fresh process "+str(i),http["prompt"],"Record launch, warm and burst timings",r,None) for i,r in enumerate(http["trials"],1)]
    add("http","HTTP startup and latency",src,rows,http["method"],"Timings are observations without an SLA gate. Local loopback only.",
        "benchmarks/http_cases.py",[metric(k.replace("_"," ")+" p95",v["p95"],"ms") for k,v in http["summary"].items()])

    src="container.json"
    c=evidence.get(src)
    rows=[case("Build, authenticate and restart",c["history"],"Non-root runtime; cited answer and ticket route; saved region survives restart",
               c,c["passed"])]
    add("container","Docker release smoke test",src,rows,"Build a fresh image, call its local port, restart and query persistent state.",
        "One local Compose instance. No cloud release.","benchmarks/container_smoke.py")

    src="estimator-local.json"
    rows=evidence.get(src)["cases"]
    add("estimator","Compute-cost estimator",src,rows,"Call the same local compute-cost tool used by the private estimator.",
        "Decimal rounding and input validation only. No invocation of the deployed Modal function.","benchmarks/estimator_cases.py")
    src = "pilot-cases.json"
    rows = [capability_case(r) for r in evidence.get(src)["cases"]]
    add("reference-app", "Reviewed mobile support workflow", src, rows,
        "Run the reference application across synthetic support requests and inspect its workflow outcomes.",
        "Disposable local CPU execution and a synthetic reviewer.",
        "benchmarks/pilot_cases.py")
    for slug, title, filename, producer in (
        ("lineage", "GraphRAG data lineage and citation integrity", "lineage-cases", "lineage_cases"),
        ("short-memory", "Short-term conversation memory", "short-memory-cases", "memory_cases"),
        ("episodic-memory", "Episodic memory and consent", "episodic-memory-cases", "memory_cases"),
        ("swarm", "Swarm orchestration and evidence review", "swarm-cases", "swarm_cases"),
        ("serverless", "Scale-to-zero latency and monthly cost", "serverless-cases", "serverless_cases"),
        ("privacy", "Privacy controls and outstanding evidence", "privacy-readiness", "privacy_readiness"),
        ("independent", "Independent policy and retrieval evaluation · first cohort", "independent-cases", "independent_cases"),
        ("independent-2", "Independent policy and retrieval evaluation · second cohort", "independent-v2", "independent_v2"),
        ("ticket-language", "Advisory ticket routing edge cases", "ticket-language", "ticket_language"),
    ):
        src = filename + ".json"
        item = evidence.get(src)
        rows = [capability_case(c) for c in item["cases"]]
        add(slug, title, src, rows, item.get("method") or item.get("scope", "Local synthetic fixtures"),
            item.get("limits") or item.get("limitations", "Single-host synthetic inputs"),
            f"benchmarks/{producer}.py", item.get("metrics", []))
        result = results[-1]
        if slug in ("lineage", "swarm"):
            result["metrics"].extend([metric("Hosted tokens consumed", 0, "tokens"),
                                      metric("Hosted inference charge", 0, "USD")])
        if slug == "swarm":
            result["findings"] = ["With access to the same two sources, the serial and parallel readers returned the same answer and citations. A reader restricted to the handbook could not answer both parts."]
            result["anti_patterns"] = ["Attribute a larger evidence set to parallelism.", "Accept the first worker response when reviews disagree."]
            result["measurement_notes"] = ["The stopwatch measures a small in-process CPU fixture. Local host cost was unmetered."]
        if slug == "serverless":
            for operation, stats in item["local_timings_ms"].items():
                result["metrics"].append(metric(operation.replace("_", " ") + " · p95", stats["p95_nearest_rank"], "ms"))
        for field in ("findings", "anti_patterns", "measurement_notes"):
            if item.get(field):
                result[field] = item[field]
    return results


def ablations(evidence):
    data=evidence.get("summary.json")
    fixtures=json.loads((ROOT/"benchmarks/cases.json").read_text())
    events=evidence.get("runs.json")
    by_case=defaultdict(list)
    for r in events:
        by_case[r["case"],r["condition"]].append(r)
    if len(events)!=data["trials"] or len(by_case)!=len(fixtures)*len(data["conditions"]):
        raise ValueError("Trial log and summary disagree")
    method=(f"Seed {data['seed']}; {data['repeats']} repeats per input and configuration. "
            "Independent databases and identical setup history for each leave-one-component-out trial.")
    method += " A case passes if every repetition meets its checks. Each distinct outcome includes its trial numbers."
    limits="Synthetic local inputs. Repeated prompts measure consistency and share a single expected answer."
    def inputs(f):
        return {k:v for k,v in f.items() if k in ("prompt","history","tenant","app","user","cohort")}
    def observation(f, key):
        runs=by_case[f["id"],key]
        stat=data["metrics"][f["id"]][key]
        expected_trials = list(range(1, data["repeats"] + 1))
        if (sorted(r["trial"] for r in runs) != expected_trials or len(runs) != stat["n"]
                or sum(r["passed"] for r in runs) != stat["passes"]):
            raise ValueError(f"Inconsistent {f['id']} / {key}")
        outcomes = {}
        for run in sorted(runs, key=lambda r: r["trial"]):
            observation = {"passed": run["passed"], "response": run["measured"]["output"], "failures": run["failures"]}
            signature = json.dumps(observation, sort_keys=True)
            outcomes.setdefault(signature, dict(observation, trials=[]))["trials"].append(run["trial"])
        return {"summary": stat, "outcomes": list(outcomes.values())}
    reports=[]
    for key in data["conditions"]:
        if key == "full":
            continue
        feature = key.removeprefix("without_")
        if key != "without_" + feature or feature not in FEATURE_NAMES:
            raise ValueError(f"Unknown ablation condition: {key}")
        rows=[]
        for f in fixtures:
            if f["target"]!=feature:
                continue
            full=observation(f,"full"); off=observation(f,key)
            rows.append(case(f["id"],inputs(f),f["checks"],full,full["summary"]["passes"]==full["summary"]["n"],
                             baseline={"actual":off,"passed":off["summary"]["passes"]==off["summary"]["n"]}))
        reports.append(report("ablation-"+feature,FEATURE_NAMES[feature],"Component ablations","runs.json",rows,method,
                              limits,"benchmarks/run.py",[
                                  metric("Enabled trials meeting checks", sum(r["actual"]["summary"]["passes"] for r in rows), "trials"),
                                  metric("Ablated trials meeting checks", sum(r["baseline"]["actual"]["summary"]["passes"] for r in rows), "trials"),
                                  metric("Trials per configuration", sum(r["actual"]["summary"]["n"] for r in rows), "trials")]))
        scorecard = feature_scorecard(feature, fixtures, events)
        reports[-1]["metrics"].extend(scorecard.pop("metrics"))
        reports[-1].update(scorecard)
    rows=[]
    for f in fixtures:
        s=observation(f,"full")
        rows.append(case(f["id"],inputs(f),f["checks"],s,s["summary"]["passes"]==s["summary"]["n"],
                         detail={"cohort":f["cohort"],"configurations":data["metrics"][f["id"]]}))
    reports.append(report("ablation-matrix","Full configuration matrix","System experiments","summary.json",rows,
                          method,limits,"benchmarks/run.py",[metric("Measured requests",len(events),"calls"),
                          metric("History requests",sum(len(r["setup"]) for r in events),"calls")]))
    return reports


def build(results, dest):
    evidence=Evidence(results)
    cap=evidence.get("capabilities.json")
    catalog=inventory()
    records=cap["reports"]
    performance = evidence.get("component-profiles.json")
    profiles = performance["profiles"]
    if set(profiles) != {str(i) for i in catalog} or set(GUIDE) != set(catalog):
        raise ValueError("Missing component scorecards")

    if len(records)!=len(catalog) or {r["id"] for r in records}!=set(catalog):
        raise ValueError("Incomplete component inventory")
    reports=[]
    for r in records:
        spec = catalog[r["id"]]
        if (r["title"], r["group"]) != (spec["capability"], spec["family"]):
            raise ValueError(f"Component title or family differs from inventory for {r['id']}")
        reports.append(report(f"cap-{r['id']:02}",r["title"],r["group"],"capabilities.json",[capability_case(c) for c in r["cases"]],
                              r["method"],r["limitations"],r["implementation"],r.get("metrics",[])))
        profile = profiles[str(r["id"])]
        cases = r["cases"]
        paired = [c for c in cases if "baseline" in c]
        n_pass = sum(c["passed"] for c in cases)
        if (profile["cases"]["total"], profile["cases"]["passed"]) != (len(cases), n_pass):
            raise ValueError(f"Profile and measured cases disagree for {r['id']}")
        guidance, mistake = GUIDE[r["id"]]
        findings = [f"{n_pass} of {len(cases)} fixture expectations matched. {guidance}"]
        improved = next((c for c in paired if c["passed"] and not c["baseline"]["passed"]), None)
        sample = improved or paired[0]
        findings.append(f"On “{sample['name']}”, the component {'met' if sample['passed'] else 'missed'} "
                        f"the expectation. The comparison {'met' if sample['baseline']['passed'] else 'missed'} it.")
        resources = profile["resources"]
        measurements = reports[-1]["metrics"]
        measurements.extend(profile["metrics"])
        measurements.extend([metric("Hosted input", resources["hosted_input_tokens"], "tokens"),
                             metric("Hosted output", resources["hosted_output_tokens"], "tokens"),
                             metric("Hosted inference charge", resources["hosted_provider_usd"], "USD")])
        for usage in resources["local_model_tokens"]:
            measurements.extend([metric(usage["label"] + " · local input", usage["input"], "fixture tokens"),
                                 metric(usage["label"] + " · local output", usage["output"], "fixture tokens")])
        if resources["local_cost_scenario"]:
            measurements.append(metric("Modeled median host cost", resources["local_cost_scenario"]["estimated_usd"], "USD"))

        reports[-1].update(findings=findings, anti_patterns=[mistake],
                           measurement_notes=[profile["timing"]["scope"], performance["denominators"],
                                              "Hosted token and provider charges cover this local run only. Local infrastructure is unpriced unless a scenario rate is supplied."],
                           profile_url="data/component-profiles.json")
    reports.extend(ablations(evidence))
    reports.extend(experiments(evidence))
    related = {
        "cap-28": ["lineage"], "cap-30": ["independent", "independent-2"], "cap-31": ["lineage"],
        "ablation-graph": ["lineage"], "ablation-rag": ["lineage", "independent-2"],
        "cap-33": ["short-memory", "episodic-memory"], "ablation-memory": ["short-memory", "episodic-memory"],
        "cap-12": ["swarm"], "ablation-a2a": ["swarm"], "cap-42": ["serverless"],
        "ablation-guardrails": ["guardrail", "independent", "independent-2"], "cap-55": ["privacy"],
    }
    titles = {r["slug"]: r["title"] for r in reports}
    for r in reports:
        r["related"] = [(slug, titles[slug]) for slug in related.get(r["slug"], [])]
    # Derive the integrity id from input files, including frozen fixtures used for joins.
    fixtures=(ROOT/"benchmarks/cases.json").read_bytes()
    if sha256(fixtures).hexdigest()!=evidence.get("summary.json")["environment"]["case_sha256"]:
        raise ValueError("Ablation results are for a different fixture revision")
    digest=sha256(json.dumps(evidence.used,sort_keys=True).encode()).hexdigest()
    links = studio_reports()
    catalog_slugs={r["slug"] for r in reports}
    if len(catalog_slugs)!=len(reports) or not set(links.values())<=catalog_slugs:
        raise ValueError("Report slug collision or unmapped builder component")
    meta={"generated_at":datetime.now(timezone.utc).isoformat(timespec="seconds"),"run_id":digest[:12],
          "source_sha256":evidence.used,"builder_components":links}
    dest.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
        stage=Path(td)/"site"; stage.mkdir()
        render_site(stage,reports,meta)
        (stage/"data").mkdir(exist_ok=True)
        for name in evidence.used:
            shutil.copyfile(results/name,stage/"data"/name)
        (stage/"data/manifest.json").write_text(json.dumps(meta,indent=2)+"\n",encoding="utf-8")
        if not all((stage/(slug+".html")).is_file() for slug in catalog_slugs):
            raise ValueError("Renderer omitted a report page")
        # Publish only generated files and retain other operator content in a custom output directory.
        shutil.copytree(stage,dest,dirs_exist_ok=True)
    print(f"{len(catalog)} capabilities; {len(reports)} detail pages. {dest/'index.html'}")
    return reports


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results",type=Path,default=ROOT/"results")
    p.add_argument("--output",type=Path,default=ROOT/"studio/benchmarks")
    args=p.parse_args()
    build(args.results,args.output)


if __name__=="__main__":
    main()
