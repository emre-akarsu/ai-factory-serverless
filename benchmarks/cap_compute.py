"""Matched CPU inference, scheduling, recovery and accounting experiments. No cloud calls."""
from concurrent.futures import ThreadPoolExecutor
import json
import time

from benchmarks.profile_meter import finish_panel, record_local_tokens
from lab_compute import (Cell, FairQueue, Router, VOCAB, VERSION, account, generate,
                         placement, select_backend, verify_draft, accelerator_available, run_backend)


_MISSING = object()


def case(name, inputs, expected, observed, *, baseline=_MISSING, baseline_label=None):
    row = dict(name=name, input=inputs, expected=expected, actual=observed, passed=observed == expected)
    if baseline is not _MISSING:
        row["baseline"] = {"actual": baseline, "passed": baseline == expected, "method": baseline_label}
    return row


def error_type(callback):
    try:
        callback()
    except (ValueError, PermissionError, ConnectionError) as exc:
        return type(exc).__name__
    return "accepted"


def panel(number, method, limitations, cases):
    finish_panel(number)
    return dict(id=number, implementation="lab_compute.py", method=method, limitations=limitations, cases=cases)


def generator(prompt, count=3):
    return {"op":"generate", "prompt":prompt, "count":count}


def run():
    clock = [100.0]
    first = Cell("cell-a", ["A"], clock=lambda: clock[0])
    second = Cell("cell-b", ["A", "B"], clock=lambda: clock[0])
    router = Router([first, second])
    request = generator(["query"])
    results = []
    try:
        where, output = router.call("A", request)
        where_b, output_b = router.call("B", request)
        denial = error_type(lambda: router.call("unknown", request))
        record_local_tokens(36, "Two routed requests", 2 * len(request["prompt"]), len(output) + len(output_b))
        results.append(panel(36, "Route the same prompt for two principals with different placement grants. Exercise fail-closed admission.",
            "Private local IPC runs one model version. No external provider or credential federation was used.", [
            case("Preferred eligible cell", {"tenant":"A",**request}, ["cell-a",["evidence","check","reply"]], [where,output]),
            case("Tenant-constrained placement", {"tenant":"B",**request}, ["cell-b",output], [where_b,output_b],
                 baseline=error_type(lambda:first.call("B",request)), baseline_label="Fixed primary cell, same authorization grants"),
            case("Unregistered principal", {"tenant":"unknown"}, "PermissionError", denial)]))

        host = generate(["evidence","check"],4)[0]
        remote = first.call("A",generator(["evidence","check"],4))
        has_gpu = accelerator_available()
        backend_observation = (run_backend(["evidence","check"],4,"accelerator") if has_gpu else remote)
        record_local_tokens(37, "Matched CPU reference and worker", 2 * len(["evidence", "check"]), len(host) + len(remote))
        parity = case("CPU backend parity",{"prompt":["evidence","check"],"tokens":4},host,backend_observation,
                      baseline=host, baseline_label="Direct Python CPU inference")
        parity["measurements"] = {"matched_backend": "CuPy/CUDA" if has_gpu else "Python CPU subprocess",
                                  "accelerator_detected": has_gpu}
        results.append(panel(37,"Compare direct Python CPU inference with the same request executed in a separate portable CPU process. Test explicit fallback.",
            "The core comparison runs on one OS. CuPy/CUDA is optional. Only a matched_backend measurement labeled CuPy/CUDA constitutes GPU parity evidence; neither run prices accelerator use.",[
            parity,
            case("Explicit CPU fallback",{"preferred":"accelerator","available":False,"allow_fallback":True},"cpu",select_backend("accelerator",True,available=False)),
            case("Accelerator required",{"preferred":"accelerator","available":False,"allow_fallback":False},"ValueError",error_type(lambda:select_backend("accelerator",False,available=False)))]))

        fq = FairQueue(capacity=4,per_tenant=2)
        events=[("A",1),("A",2),("A",3),("B",4),("C",5),("D",6)]
        accepted=[fq.offer(t,i) for t,i in events]
        fifo = [list(event) for event, admitted in zip(events,accepted) if admitted]
        dispatched=[list(fq.take()) for _ in range(4)]
        results.append(panel(38,"Enqueue an ordered multi-tenant burst, compare admitted requests to per-tenant and total limits, then drain in round-robin order.",
            "Single-process bounded queue with equal tenant weights. This does not measure geographic contention, high-load latency or distributed fairness.",[
            case("Burst admission",{"arrivals":events,"per_tenant":2,"capacity":4},[True,True,False,True,True,False],accepted),
            case("Round-robin fairness",{"accepted":[1,2,4,5]},[["A",1],["B",4],["C",5],["A",2]],dispatched,
                 baseline=fifo, baseline_label="FIFO over the same admitted requests"),
            case("Re-admit after draining",{"tenant":"D","item":7},[None,True],[fq.take(),fq.offer("D",7)])]))

        loops=120
        start=time.perf_counter()
        batches=[generate([VOCAB[i%len(VOCAB)]],8)[0] for i in range(loops)]
        seconds=time.perf_counter()-start
        record_local_tokens(39, "Single-token prompts in timed batch", len(batches), sum(map(len, batches)))
        accepted_total=sum(len(batch)==8 for batch in batches)
        cpu_usd=account(seconds,accepted_total,watts=15,pue=1.2,grid_g_kwh=300,usd_hour=.05)["usd"]
        gpu_usd=account(seconds,accepted_total,watts=150,pue=1.2,grid_g_kwh=300,usd_hour=.8)["usd"]
        pricing=case("Same-runtime price sensitivity",{"seconds":seconds,"CPU_rate_USD_per_hour":.05,
            "hypothetical_GPU_rate_USD_per_hour":.8,"assumption":"identical elapsed time"},16.0,round(gpu_usd/cpu_usd,6))
        pricing["measurements"]={"actual_host_wall_ms":seconds*1000,"CPU_scenario_USD":cpu_usd,"hypothetical_GPU_scenario_USD":gpu_usd}
        results.append(panel(39,"Serve a fixed four-token vocabulary causal attention model with explicit public fixture weights. Time 120 local eight-token decodes and price the measured interval under two assumed tariffs.",
            "Weights are hand-authored for verification; they have no language-quality claim. GPU time, provider expenses and actual GPU energy were not measured.",[
            case("Fixed-weight inference",{"version":VERSION,"prompt":["query"],"tokens":8},["evidence","check","reply","query"]*2,batches[0],
                 baseline=generate(["query"],8,reuse=False)[0], baseline_label="Reference full-prefix greedy inference"),
            case("Batch completion",{"requests":loops,"tokens_per_request":8},loops,accepted_total), pricing,
            case("Unknown token",{"prompt":["outside"]},"ValueError",error_type(lambda:generate(["outside"],1)))]))

        prompt=["query","evidence","check"]
        cached,ncached=generate(prompt,12,True)
        rebuilt,nrebuilt=generate(prompt,12,False)
        record_local_tokens(40, "Cached and full-prefix comparison", 2 * len(prompt), len(cached) + len(rebuilt))
        correct = verify_draft(prompt,cached[:4])
        mismatch=verify_draft(prompt,[cached[0],next(t for t in VOCAB if t!=cached[1]),cached[2]])
        results.append(panel(40,"Compare greedy decoding with serial cached K/V projections against rebuilding all prefix projections at each token. Verify matched and deliberately diverging draft blocks.",
            "The verifier is serial and uses explicit candidate tokens. Projection counts demonstrate reuse; they do not establish batched GPU speculation throughput.",[
            case("Output parity",{"prompt":prompt,"decode":12,"baseline":"full-prefix recompute"},rebuilt,cached,
                 baseline=rebuilt, baseline_label="Full-prefix recomputation"),
            case("Projection count",{"prefix":3,"steps":12},15,ncached,
                 baseline=nrebuilt, baseline_label="Full-prefix recomputation"),
            case("Accepted draft",{"prompt":prompt,"draft":cached[:4]},dict(tokens=cached[:4],accepted=4),correct),
            case("Corrected divergent draft",{"prompt":prompt,"draft_mutation":"second proposal wrong"},dict(tokens=cached[:2],accepted=1),mismatch)]))

        wire=first.call("A",{"op":"prefill","prompt":prompt})
        split=second.call("A",{"op":"decode","state":wire,"count":12})
        invalid=dict(wire,version="different-weights")
        costs=[8,1,7,2]
        assignment,loads=placement(costs,2)
        def invoke(job):
            i,count=job
            return [first,second][assignment[i]].call("A",generator(["query"],count))
        with ThreadPoolExecutor(max_workers=2) as executor:
            received=list(executor.map(invoke,enumerate(costs)))
        record_local_tokens(41, "Split decode and four scheduled one-token prompts", len(prompt) + len(received), len(split) + sum(map(len, received)))
        results.append(panel(41,"Serialize prefill K/V on one worker and decode on another. Run four jobs on two CPU workers with longest-first placement and compare outputs against direct inference.",
            "The processes are independent but share one physical host. Load units are estimated output tokens. No cross-node network or accelerator fabric was measured.",[
            case("Cross-process prefill/decode parity",{"prefill":"cell-a","decode":"cell-b","wire_bytes":len(json.dumps(wire).encode())},cached,split,
                 baseline=cached, baseline_label="Direct prefill and decode in one process"),
            case("Version mismatch",{"version":invalid["version"]},"ValueError",error_type(lambda:second.call("A",{"op":"decode","state":invalid,"count":1}))),
            case("Balanced placement",{"token_costs":costs,"workers":2},[9,9],loads,
                 baseline=[sum(costs[i::2]) for i in range(2)], baseline_label="Round-robin assignment"),
            case("Parallel results match",{"job_assignments":assignment},[generate(["query"],n)[0] for n in costs],received)]))

        # The process really exits; the request crosses a broken pipe and is replayed
        # only after the router verifies the alternate cell's eligibility.
        first.process.kill()
        first.process.wait()
        failover=router.call("A",request)
        without_replica = error_type(lambda:Router([first]).call("A",request))
        clock[0]+=10
        early=second.reclaim(11)
        reclaimed=second.reclaim(10)
        zero=second.process is None and first.process is None
        starts=second.starts
        reactivated=router.call("A",request)
        record_local_tokens(42, "Successful failover and reactivation requests", 2 * len(request["prompt"]), len(failover[1]) + len(reactivated[1]))
        results.append(panel(42,"Kill a running local worker and submit an immutable request through the router. Reclaim its replacement at the idle threshold and wake it with another request.",
            "The kill, failover, shutdown and new process are real. The idle clock is injected and both cells share one host and failure domain. Multi-region failover and provider costs remain untested.",[
            case("Replay following worker crash",{"terminate":"cell-a","request":request},["cell-b",output],list(failover),
                 baseline=without_replica, baseline_label="Single-cell router after the same crash"),
            case("Idle threshold",{"elapsed":10,"tested_thresholds":[11,10]},[False,True,True],[early,reclaimed,zero]),
            case("Reactivation",{"request":request},["cell-b",output,1],[*reactivated,second.starts-starts])]))

        emissions=account(seconds,accepted_total,watts=15,pue=1.2,grid_g_kwh=300,usd_hour=.05)
        sensitivity=account(seconds,accepted_total,watts=30,pue=1.2,grid_g_kwh=300,usd_hour=.05)
        energy_case=case("Power sensitivity",{"measured_wall_seconds":seconds,"accepted_sequences":accepted_total,
            "assumed_watts":[15,30],"assumed_PUE":1.2,"assumed_grid_g_per_kWh":300},2.0,
            round(sensitivity["grams_per_accepted"]/emissions["grams_per_accepted"],6))
        energy_case["measurements"]={"modeled_g_per_accepted":emissions["grams_per_accepted"],"modeled_kWh":emissions["kwh"]}
        results.append(panel(59,"Convert an observed local batch interval to energy and carbon scenarios with an explicit power draw, overhead factor, grid intensity and accepted-work denominator.",
            "Only wall time and completed sequences were measured. Coefficients are illustrative assumptions; totals are not device telemetry or an environmental footprint assessment.",[
            energy_case,case("Known one-hour conversion",{"seconds":3600,"watts":100,"PUE":1.2,"grid_g_per_kWh":400,"accepted":20},2.4,
                account(3600,20,watts=100,pue=1.2,grid_g_kwh=400,usd_hour=.1)["grams_per_accepted"],
                baseline=account(3600,20,watts=100,pue=1,grid_g_kwh=400,usd_hour=.1)["grams_per_accepted"],
                baseline_label="IT energy only, omit facility overhead"),
            case("No accepted work",{"seconds":1,"accepted":0},None,account(1,0,watts=15,pue=1.2,grid_g_kwh=300,usd_hour=.05)["grams_per_accepted"])]))
        return results
    finally:
        first.stop()
        second.stop()
