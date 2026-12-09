"""Compare container replacement with an ephemeral DB and a checked single-writer bundle."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import tempfile
import time

from factory import checkpoint
from factory.checkpoint import checkpointed_asgi
from factory.web import make_asgi


class FakeVolume:
    """Independent mounts share only bytes explicitly committed into backend."""
    def __init__(self, mount, backend):
        self.mount, self.backend = Path(mount), backend
        self.fail = self.lose = False
        self.commits = 0

    def reload(self):
        path = self.mount / checkpoint.FILE
        if "head" in self.backend:
            path.write_bytes(self.backend["head"])
        else:
            path.unlink(missing_ok=True)

    def commit(self):
        self.commits += 1
        if self.fail:
            raise OSError("commit outcome uncertain")
        if not self.lose:
            self.backend["head"] = (self.mount / checkpoint.FILE).read_bytes()


async def request(app, prompt=None, token=b"0123456789abcdef", on_send=None):
    path = "/v1/ask" if prompt is not None else "/healthz"
    scope = {"type":"http", "method":"POST" if prompt is not None else "GET", "path":path,
             "headers":[(b"authorization",b"Bearer "+token),(b"content-type",b"application/json")]}
    events = []
    async def receive():
        return {"type":"http.request","body":json.dumps({"prompt":prompt}).encode(),"more_body":False}
    async def send(event):
        if on_send:
            on_send()
        events.append(event)
    await app(scope, receive, send)
    return events[0]["status"], json.loads(events[-1]["body"])


async def shutdown(app):
    async def receive():
        return {"type":"lifespan.shutdown"}
    async def send(event):
        if event["type"] != "lifespan.shutdown.complete":
            raise RuntimeError("Application shutdown failed")
    await app({"type":"lifespan"}, receive, send)


TOKEN = "0123456789abcdef"
MEMORY = ["Remember my region is York", "restart", "What is my region?"]
EFFECT = ["Dry run set CRM account northstar stage pilot", "Approve proposal <hash>",
          "restart", "Run next approved job", "Show receipt <hash>"]
HANDBOOK = ["Who owns Orion?", "restart", "Who owns Orion?"]


async def _run(inputs, durable, base):
    backend, services, volumes, outputs = {}, [], [], []
    def start():
        folder = base / str(len(services))
        folder.mkdir(parents=True)
        if durable:
            volume = FakeVolume(folder, backend)
            volumes.append(volume)
            app = checkpointed_asgi(lambda db: make_asgi(db, TOKEN), folder, volume)
        else:
            app = make_asgi(str(folder / "factory.sqlite"), TOKEN)
        services.append(app)
        return app

    current = start()
    digest = ""
    started = time.perf_counter()
    for command in inputs:
        if command == "restart":
            await shutdown(current)
            current = start()
            continue
        prompt = command.replace("<hash>", digest)
        status, result = await request(current, prompt)
        if status != 200:
            raise RuntimeError(f"HTTP {status} for {command}")
        answer = result["answer"]
        if match := re.search(r"Approve proposal ([0-9a-f]{64})", answer):
            digest = match[1]
        outputs.append(answer)
    await shutdown(current)
    return {"outputs":outputs, "elapsed_ms":round((time.perf_counter()-started)*1000, 2),
            "bundle_bytes":len(backend.get("head",b"")), "commits":sum(v.commits for v in volumes)}


async def scenarios(root):
    cases = []
    for name, prompts, expected in (
        ("remember-after-container-replacement", MEMORY, "York"),
        ("approved-queue-and-receipt-after-replacement", EFFECT, '"stage":"pilot"'),
        ("public-handbook-negative-control", HANDBOOK, "Tamsin Calder"),
    ):
        full = await _run(prompts, True, root / (name + "-volume"))
        reduced = await _run(prompts, False, root / (name + "-ephemeral"))
        for result in (full, reduced):
            result["passed"] = expected in result["outputs"][-1]
        cases.append({"id":name, "inputs":prompts, "expected_final_substring":expected,
                      "checkpoint":full, "ephemeral":reduced})
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as temp:
        cases = asyncio.run(scenarios(Path(temp)))
    args.output.mkdir(parents=True, exist_ok=True)
    summary = {"cases":len(cases), **{
        key+"_pass":sum(row[key]["passed"] for row in cases) for key in ("checkpoint","ephemeral")
    }}
    (args.output/"checkpoint-cases.json").write_text(json.dumps({"summary":summary,"cases":cases},indent=2)+"\n")
    lines = ["# State after container replacement", "",
             "Each pair sends the same authenticated commands through the ASGI app, replaces its private filesystem, and reads the result. The local volume double makes only committed files visible to the replacement. Times cover the entire case on this machine. Modal storage and cold starts were not measured.", "",
             "| Case | Checkpoint | Ephemeral | Committed bundle | Writes |",
             "|---|---|---|---:|---:|"]
    for row in cases:
        c,e=row["checkpoint"],row["ephemeral"]
        lines.append(f"| {row['id']} | {'pass' if c['passed'] else 'fail'} | "
                     f"{'pass' if e['passed'] else 'fail'} | {c['bundle_bytes']} B | {c['commits']} |")
    for row in cases:
        lines.extend(["","## "+row["id"],"",*[f"{i}. {p}" for i,p in enumerate(row["inputs"],1)],
                      "", "With persistence — "+row["checkpoint"]["outputs"][-1],
                      "", "With ephemeral storage — "+row["ephemeral"]["outputs"][-1]])
    lines.extend(["", "## Deployment limits", "",
        "Use one deployment, one writer, one input at a time, a dedicated pre-created Volume and recreate rollouts. A generation comparison can detect an observed conflict. An overlapping writer can still race the check, so exclusive ownership must hold across releases. Each successful POST copies both SQLite databases and commits an 8 MiB maximum bundle. A failed or uncertain commit returns HTTP 503 and blocks that process until restart. Check the receipt before replaying a command. This option has no automatic failover, independent disaster-recovery copy or billing enforcement. An allocated Volume can incur storage charges at zero running containers."])
    (args.output/"checkpoint-cases.md").write_text("\n".join(lines)+"\n")
    print(json.dumps(summary))
    return int(summary["checkpoint_pass"] != len(cases) or summary["ephemeral_pass"] != 1)


if __name__ == "__main__":
    raise SystemExit(main())
