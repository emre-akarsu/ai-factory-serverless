"""Run the Studio read-only evidence swarm locally with a trusted synthetic tenant.

python factory_swarm.py --config swarm.json --tenant north
python factory_swarm.py --prompt "What is the recovery window?"
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import time

from factory.actions import guard
from lab_control import run_team

DEFAULT_PROMPT = "What are the retention period and recovery window?"
SOURCE_NAMES = ("handbook", "runbook", "archive")
# Fixed local snapshots. No agent can address a filesystem path or another tenant.
PACKS = {
    "north": {"handbook": "retention: 30 days\nowner: North operations",
              "runbook": "recovery: 8 hours\nowner: North operations",
              "archive": "retention: 60 days\nowner: North operations"},
    "south": {"handbook": "retention: 14 days\nowner: South operations",
              "runbook": "recovery: 4 hours\nowner: South operations",
              "archive": "retention: 21 days\nowner: South operations"},
}
TOPICS = {
    "retention": "retention", "retention period": "retention", "retention policy": "retention",
    "recovery": "recovery", "recovery time": "recovery", "recovery window": "recovery",
    "owner": "owner", "service owner": "owner",
}


def default_config():
    return {"schema": "relay.swarm.v1", "title": "Evidence swarm", "prompt": DEFAULT_PROMPT,
            "sources": ["handbook", "runbook"], "maxParallel": 2, "maxSteps": 3, "deadlineMs": 2000}


def validate(config):
    if not isinstance(config, dict) or set(config) != set(default_config()) or config["schema"] != "relay.swarm.v1":
        raise ValueError("Expected the Studio relay.swarm.v1 configuration")
    for key, limit in (("title", 70), ("prompt", 300)):
        if not isinstance(config[key], str) or not config[key].strip() or len(config[key]) > limit:
            raise ValueError(f"Invalid {key}")
    sources = config["sources"]
    if (not isinstance(sources, list) or not 1 <= len(sources) <= len(SOURCE_NAMES)
            or any(s not in SOURCE_NAMES for s in sources) or len(sources) != len(set(sources))):
        raise ValueError("Select distinct supported source names")
    for key, lower, upper in (("maxSteps", 1, 4), ("maxParallel", 1, 3), ("deadlineMs", 1, 10000)):
        if type(config[key]) is not int or not lower <= config[key] <= upper:
            raise ValueError(f"{key} must be an integer from {lower} to {upper}")


def _topics(prompt):
    text = " ".join(prompt.lower().strip().rstrip("?.").split())
    if re.fullmatch(r"who is (?:the )?(?:service )?owner", text):
        return ["owner"]
    text = re.sub(r"^(?:what (?:is|are)|give me|list|show me) ", "", text)
    parts = re.split(r"\s*(?:,\s*(?:and\s+)?|\s+and\s+)\s*", text)
    topics = [TOPICS.get(part.removeprefix("the ")) for part in parts]
    return list(dict.fromkeys(topics)) if topics and all(topics) else []


def _read(source, text, topics):
    digest = sha256(text.encode()).hexdigest()
    found = []
    for line, entry in enumerate(text.splitlines(), 1):
        topic, value = entry.split(": ", 1)
        if topic in topics:
            found.append({"source": source, "line": line, "sha256": digest, "topic": topic, "value": value})
    return found


def _verify(topics, proposals, snapshot):
    if proposals.keys() != snapshot.keys():
        return "invalid_evidence", {}, []
    answers = {}
    evidence = []
    for source, citations in sorted(proposals.items()):
        expected = _read(source, snapshot[source], topics)
        if citations != expected:
            return "invalid_evidence", {}, []
        for item in citations:
            key, value = item["topic"], item["value"]
            if key in answers and answers[key] != value:
                return "conflicting_evidence", {}, []
            answers[key] = value
            evidence.append(item)
    if any(key not in answers for key in topics):
        return "insufficient_evidence", {}, []
    return "answered", {key: answers[key] for key in topics}, evidence


def run(config=None, *, tenant="north", clock=time.monotonic, single_analyst=False):
    config = default_config() if config is None else config
    validate(config)
    if tenant not in PACKS:
        raise ValueError("Unknown local tenant")
    sources = tuple(config["sources"])
    snapshot = {source: PACKS[tenant][source] for source in sources}
    start = clock()
    deadline = start + config["deadlineMs"] / 1000
    tasks = {source: [] for source in sources}
    tasks["verify"] = list(sources)
    topics = _topics(config["prompt"])
    receipt = {"tenant": tenant, "status": None, "answers": {}, "citations": [], "tasks_admitted": 0,
               "plan": tasks, "execution": "single analyst" if single_analyst else "swarm",
               "max_parallel": 1 if single_analyst else min(len(sources), config["maxParallel"])}
    if guard(config["prompt"]):
        receipt["status"] = "blocked"
    elif not topics:
        receipt["status"] = "unsupported_request"
    elif len(tasks) > config["maxSteps"]:
        receipt["status"] = "budget_exceeded"
    else:
        def work(name, dependencies):
            if clock() >= deadline:
                raise TimeoutError
            if name == "verify":
                return _verify(topics, dependencies, snapshot)
            return _read(name, snapshot[name], topics)

        receipt["tasks_admitted"] = len(tasks)
        try:
            if single_analyst:
                findings = {source: work(source, {}) for source in sources}
                verified = work("verify", findings)
            else:
                verified = run_team(tasks, work, budget=config["maxSteps"], workers=config["maxParallel"])["verify"]
            if clock() >= deadline:
                raise TimeoutError
            receipt["status"], receipt["answers"], receipt["citations"] = verified
        except TimeoutError:
            receipt["status"] = "deadline_exceeded"
    receipt["elapsed_ms"] = round(1000 * (clock() - start), 4)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, help="Studio swarm.json export")
    parser.add_argument("--tenant", choices=tuple(PACKS), default="north")
    parser.add_argument("--prompt", help="Override the exported question")
    args = parser.parse_args()
    try:
        config = default_config()
        if args.config is not None:
            with args.config.open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                raise ValueError("Configuration exceeds 16 KiB")
            config = json.loads(raw)
        validate(config)
        if args.prompt is not None:
            config["prompt"] = args.prompt
        receipt = run(config, tenant=args.tenant)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
