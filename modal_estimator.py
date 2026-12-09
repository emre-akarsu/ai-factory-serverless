"""Private Modal deployment for the existing compute-cost tool, plus its smoke test."""
import argparse
import json
from pathlib import Path

import modal

APP_NAME = "factory-compute-estimator"
app = modal.App(APP_NAME)
# Only the estimator module and its import dependency enter this component image.
source = Path(__file__).resolve().parent / "factory"
image = modal.Image.debian_slim(python_version="3.12")
for name in ("__init__.py", "actions.py", "decisions.py"):
    image = image.add_local_file(source / name, f"/root/factory/{name}")


@app.function(image=image, cpu=(0.125, 0.5), memory=(128, 256), min_containers=0,
              max_containers=1, buffer_containers=0, scaledown_window=2,
              timeout=15, retries=0, restrict_modal_access=True)
def estimate(minutes: int, usd_per_hour: str) -> dict:
    from factory.actions import mcp_rpc
    reply = mcp_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "estimate_compute",
                                "arguments": {"minutes": minutes, "usd_per_hour": usd_per_hour}}})
    result = reply["result"]
    return {"ok": not result.get("isError", False), "text": result["content"][0]["text"]}


def validate(call):
    cases = [(90, "0.20", True, "USD 0.30"), (0, "9.99", True, "USD 0.00"),
             (1, "0.30", True, "USD 0.01"),
             (-1, "0.20", False, "minutes must be an integer between 0 and 999999")]
    results = []
    for minutes, rate, ok, expected in cases:
        observed = call(minutes, rate)
        if observed != {"ok": ok, "text": expected}:
            raise RuntimeError(f"Unexpected response for ({minutes}, {rate}): {observed!r}")
        results.append({"minutes": minutes, "usd_per_hour": rate, **observed})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("local", "remote"))
    parser.add_argument("--environment", help="required for a deployed function lookup")
    args = parser.parse_args()
    if args.mode == "remote":
        if not args.environment:
            parser.error("provide the deployed Modal environment")
        invoke = modal.Function.from_name(APP_NAME, "estimate", environment_name=args.environment).remote
    else:
        invoke = estimate.local
    print(json.dumps({"execution": args.mode, "cases": validate(invoke)}, indent=2))
