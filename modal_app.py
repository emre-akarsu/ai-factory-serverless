"""Scale-to-zero pilot. Use the gated release workflow to deploy."""

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

import modal

APP_NAME = "factory-ops-demo"
LOCAL_MANIFEST = Path(__file__).with_name("app.json")
CONTAINER_MANIFEST = "/root/app.json"
app = modal.App(APP_NAME)
STATE_MODE = os.environ.get("FACTORY_STATE_MODE") or "ephemeral"
if STATE_MODE not in {"ephemeral", "checkpoint-v1"}:
    raise ValueError("FACTORY_STATE_MODE must be ephemeral or checkpoint-v1")

state_volume = (
    modal.Volume.from_name("factory-ops-demo-checkpoint", version=1, create_if_missing=False)
    if STATE_MODE == "checkpoint-v1" else None
)


def exclude_build_file(path):
    """Include the runtime package's source, UI and fixture formats only."""
    return path.suffix != ".py" and path.name not in {"catalog.json", "ui.html"}


image = (
    modal.Image.debian_slim(python_version="3.12")
    .add_local_python_source("factory", "interoperability", ignore=exclude_build_file)
    .add_local_file(LOCAL_MANIFEST, CONTAINER_MANIFEST)
)


def install_principal_registry():
    """Optional digest/role registry arrives through the private Modal app secret."""
    raw = os.environ.get("FACTORY_PRINCIPALS_JSON")
    if raw is None:
        return
    if len(raw.encode("utf-8")) > 131072:
        raise ValueError("Registry too large")
    from factory.web import read_registry

    descriptor, name = tempfile.mkstemp(prefix="factory-principals-", suffix=".json")
    path = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(raw)
        read_registry(path)
    except (ValueError, OSError, RecursionError):
        path.unlink(missing_ok=True)
        raise ValueError("Invalid Modal principal registry") from None
    os.environ["FACTORY_PRINCIPALS_FILE"] = name


@app.function(
    image=image,
    secrets=[modal.Secret.from_name("factory-demo-auth", required_keys=["FACTORY_API_TOKEN"])],
    env={"FACTORY_STATE_MODE": STATE_MODE, "FACTORY_MANIFEST": CONTAINER_MANIFEST},
    volumes={"/state": state_volume} if state_volume is not None else {},
    min_containers=0,
    buffer_containers=0,
    max_containers=1,
    scaledown_window=2,
    cpu=(0.125, 1.0),
    memory=(128, 256),
    timeout=30,
    restrict_modal_access=state_volume is None,
)
@modal.concurrent(max_inputs=1)
@modal.asgi_app()
def api():
    from factory.web import make_asgi

    install_principal_registry()
    token = os.environ["FACTORY_API_TOKEN"]
    if state_volume is None:
        return make_asgi("/tmp/factory-demo.sqlite3", token)
    from factory.checkpoint import checkpointed_asgi

    return checkpointed_asgi(lambda path: make_asgi(path, token), "/state", state_volume)


def release_settings(env, today):
    """Check a dated operator attestation before making any remote API call."""
    required = ("EXPECTED_MODAL_WORKSPACE", "MODAL_ENVIRONMENT", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
    if any(not env.get(key, "").strip() for key in required):
        raise ValueError("Missing protected deployment settings or credential bindings")
    if env.get("MODAL_NET_SPEND_LIMIT_USD") != "0" or env.get("MODAL_CAP_CHECKED_ON") != today:
        raise ValueError("Owner must verify a zero net-spend limit for this workspace today (UTC)")
    revision = env.get("GITHUB_SHA", "")
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("A full tested commit SHA is required for the deployment tag")
    return env["EXPECTED_MODAL_WORKSPACE"], env["MODAL_ENVIRONMENT"], revision


def check_health(environment):
    handle = modal.Function.from_name(APP_NAME, "api", environment_name=environment)
    url = handle.get_web_url()
    if not url or urlparse(url).scheme != "https":
        raise RuntimeError("Modal did not return an HTTPS endpoint")
    with urlopen(url.rstrip("/") + "/healthz", timeout=60) as response:
        if response.status != 200 or json.loads(response.read(1024)) != {"status": "ok"}:
            raise RuntimeError("Deployed health check failed")
    print(f"Verified health endpoint at {url}")


def deploy():
    today = datetime.now(timezone.utc).date().isoformat()
    workspace, environment, revision = release_settings(os.environ, today)
    from factory.engine import from_manifest

    from_manifest(LOCAL_MANIFEST)
    active = modal.Workspace.from_context()
    active.hydrate()
    if active.name != workspace:
        raise ValueError("Token authenticates to a different workspace from the verified spend limit")
    subprocess.run(
        [sys.executable, "-m", "modal", "deploy", "--env", environment, "--tag", revision,
         "--strategy", "recreate", "modal_app.py"],
        check=True,
    )
    check_health(environment)


if __name__ == "__main__":
    if sys.argv[1:] != ["deploy"]:
        raise SystemExit("Use python modal_app.py deploy after the local verification gates")
    deploy()
