"""Build the OCI image and exercise authenticated requests through its published port."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    project = "factory-smoke-" + uuid4().hex[:10]
    token = secrets.token_urlsafe(32)
    env = dict(os.environ, FACTORY_API_TOKEN=token, FACTORY_PORT="0")
    compose = ["docker", "compose", "-p", project, "-f", str(root/"compose.yaml")]
    def docker(args):
        return subprocess.check_output(compose+args,cwd=root,env=env,text=True).strip()
    def query(prompt):
        address = docker(["port","app","8180"])
        with urlopen(Request("http://"+address+"/v1/ask",data=json.dumps({"prompt":prompt}).encode(),
                headers={"Content-Type":"application/json","Authorization":"Bearer "+token}),timeout=10) as response:
            return json.load(response)
    try:
        docker(["up","--build","--wait","--wait-timeout","120","-d"])
        first=query("Who owns Orion?")
        decision=query("Classify ticket: My invoice has a duplicate charge")
        query("Remember my region is Oslo")
        docker(["restart","app"])
        docker(["up","--wait","--wait-timeout","120","-d"])
        last=query("What is my region?")
        uid=docker(["exec","-T","app","id","-u"])
        if not ("tamsin" in first["citations"] and decision["answer"]=="billing" and "Oslo" in last["answer"] and uid=="65532"):
            raise RuntimeError("container smoke check failed")
        image=docker(["images","app","-q"]).splitlines()[0]
        report={"passed":True,"base":"pinned python:3.12-slim","image_id":image,"runtime_uid":uid,
                "before_restart":{"Who owns Orion?":first["answer"],"Classify ticket: My invoice has a duplicate charge":decision["answer"]},
                "history":"Remember my region is Oslo","after_restart":{"What is my region?":last["answer"]}}
        args.output.mkdir(parents=True,exist_ok=True)
        (args.output/"container.json").write_text(json.dumps(report,indent=2)+"\n")
        print("Container smoke passed with persistent state after restart.")
    finally:
        # This run exclusively owns its randomly named Compose project, image and test volume.
        docker(["down","--volumes","--rmi","local"])


if __name__=="__main__":
    main()
