"""Paired real loopback and in-process executions on fixed specialist and tool inputs."""
import argparse
import json
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
from time import perf_counter_ns

from factory.actions import invoke, mcp_rpc
from interoperability.a2a_http import client, running_server
from interoperability.mcp_stdio import VERSIONS

ROOT = Path(__file__).resolve().parents[1]
PEER_CASES = ("P1", "P2", "P3")
TOOL_CASES = (
    ("estimate_compute", {"minutes": 45, "usd_per_hour": "0.40"}),
    ("demo_crm_lookup", {"slug": "northstar"}),
)


def timed(call):
    start = perf_counter_ns()
    result = call()
    return result, (perf_counter_ns() - start) / 1e6


def tool(name, arguments, rid):
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def subprocess_calls():
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": VERSIONS[0], "clientInfo": {"name": "local-bench", "version": "1"}, "capabilities": {}}}
    transcript = [init, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    transcript.extend(tool(name, args, i) for i, (name, args) in enumerate(TOOL_CASES, 3))
    frames = "".join(json.dumps(req) + "\n" for req in transcript)
    task = subprocess.run([sys.executable, "-m", "interoperability.mcp_stdio"], cwd=ROOT,
                          input=frames, text=True, capture_output=True, check=True, timeout=5)
    return [json.loads(line) for line in task.stdout.splitlines()]


def evaluate(repeats=5):
    if not 1 <= repeats <= 100:
        raise ValueError("repeats must be 1 to 100")
    token = secrets.token_hex(32)
    peer_cases = []
    with running_server(token) as port:
        for sev in PEER_CASES:
            label = f"Delegate incident {sev} to triage"
            timings = []
            local_ms = []
            for _ in range(repeats):
                message, ms = timed(lambda: client(port, token, sev))
                local, local_time = timed(lambda: invoke(label))
                timings.append(ms)
                local_ms.append(local_time)
            disabled = client(port, token, sev, enabled=False)
            peer_cases.append({"input": sev, "prompt": label, "http_answer": message["parts"][0]["text"],
                               "in_process_answer": local["answer"], "disabled": disabled,
                               "same_answer": local["answer"] == message["parts"][0]["text"],
                               "http_ms_samples": timings, "in_process_ms_samples": local_ms,
                               "http_median_ms": statistics.median(timings),
                               "in_process_median_ms": statistics.median(local_ms)})
    wire, total_ms = timed(subprocess_calls)
    tools = []
    for i, (name, args) in enumerate(TOOL_CASES, 3):
        local = mcp_rpc(tool(name, args, i))
        response = next(r for r in wire if r["id"] == i)
        tools.append({"tool": name, "arguments": args, "result": response["result"],
                      "same_result": response == local})
    return {
        "timing_definition": "A2A HTTP timing includes GET discovery and POST message on new loopback connections, server already started; MCP timing includes subprocess startup, negotiation, tools/list, two calls and exit. Local measurements only.",
        "repeats": repeats, "a2a": peer_cases, "mcp": tools, "mcp_session_total_ms": total_ms,
        "mcp_agreed_version": wire[0]["result"]["protocolVersion"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("results"))
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    report = evaluate(args.repeats)
    args.output.mkdir(exist_ok=True, parents=True)
    path = args.output / "protocol-report.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(path, f"{sum(r['same_answer'] for r in report['a2a'])}/3 peer answers",
          f"{sum(r['same_result'] for r in report['mcp'])}/2 tool results")
