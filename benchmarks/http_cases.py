"""Measure a fresh local HTTP process, first answer and warm response on synthetic inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
import os
from pathlib import Path
import platform
import secrets
import selectors
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

PROMPT = "What is the Atlas recovery window?"


def elapsed(start):
    return round((time.perf_counter() - start) * 1000, 3)


def trial(folder, index):
    token = secrets.token_urlsafe(32)
    env = {k:v for k,v in os.environ.items() if not k.startswith("FACTORY_")}
    env["FACTORY_API_TOKEN"] = token
    start = time.perf_counter()
    command = [sys.executable, "-m", "factory.web", "--port", "0", "--db", str(folder / f"case-{index}.sqlite")]
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) as process:
        try:
            with selectors.DefaultSelector() as reader:
                reader.register(process.stdout, selectors.EVENT_READ)
                if not reader.select(10):
                    raise RuntimeError("Local server missed the 10-second readiness deadline")
                address = process.stdout.readline().strip().split()[-1]
            url = "http://" + address
            with urlopen(url + "/healthz", timeout=5) as result:
                assert json.load(result) == {"status": "ok"}
            ready = elapsed(start)
            def ask(_):
                before = time.perf_counter()
                request = Request(url+"/v1/ask", data=json.dumps({"prompt":PROMPT}).encode(),
                                  headers={"Content-Type":"application/json","Authorization":"Bearer "+token})
                with urlopen(request, timeout=10) as result:
                    response = json.load(result)
                if "24 hours" not in response["answer"] or response["citations"] != ["atlas"]:
                    raise RuntimeError("Incorrect answer on the HTTP path")
                return {"ms":elapsed(before),"cached":response["cached"]}
            first = ask(0)
            first_total = elapsed(start)
            warm = [ask(i) for i in range(8)]
            burst_start = time.perf_counter()
            with ThreadPoolExecutor(max_workers=4) as pool:
                burst = list(pool.map(ask, range(4)))
            burst_ms = elapsed(burst_start)
            if first["cached"] or not all(item["cached"] for item in warm + burst):
                raise RuntimeError("unexpected cache state")
            return dict(ready_ms=ready, first_from_launch_ms=first_total, first_request_ms=first["ms"],
                        warm_ms=[x["ms"] for x in warm], burst_ms=[x["ms"] for x in burst], four_wall_ms=burst_ms)
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("results"))
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        trials=[trial(Path(folder),i) for i in range(10)]
    stats={}
    for key in trials[0]:
        samples=[item for t in trials for item in (t[key] if isinstance(t[key],list) else [t[key]])]
        stats[key]=dict(n=len(samples),p50=round(statistics.median(samples),3),
                        p95=sorted(samples)[ceil(.95*len(samples))-1])
    args.output.mkdir(exist_ok=True,parents=True)
    report=dict(prompt=PROMPT,environment=platform.platform(),python=platform.python_version(),summary=stats,trials=trials,
                method="Ten fresh processes and databases on loopback, one first ask, eight warm sequential repeats and a four-request burst. No Modal allocation, network round trip to a region or image pull.")
    (args.output/"http.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
