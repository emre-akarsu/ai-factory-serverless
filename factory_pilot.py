"""Run a scoped, extractive support assistant with five local factory labs.

    python factory_pilot.py --review approve
    python factory_pilot.py "How long are records kept?" --tenant south --review reject

Each CLI run creates a disposable SQLite workspace and a fresh operator signing key.
The operator selects a synthetic reviewer decision. Local fixture identities stand in
for login. No credentials, network, hosted LLM or billed service is required.

The default path uses delegated retrieval, an immutable index, byte-level citations,
a CPU attention routing fixture, a two-agent DAG, review, a stage ledger and scoped
mobile event replay. Graph and image search, remote MCP/A2A, voice, commerce,
self-learning promotions, accelerator and failover drills are optional specialist
trials in benchmarks/cap_*.py. Run those separately for their individual evidence.
"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from factory.actions import guard
from factory.web import Principal
from lab_assurance import AssuranceBook
from lab_compute import generate
from lab_control import ControlPlane, run_team
from lab_interaction import MobileState
from lab_knowledge import IndexReleases, parse_passages

DEFAULT_PROMPT = "How long are support records kept?"
HANDBOOK = {
    "north": b"Support records are kept for 30 days.\nRefund requests require a receipt.",
    "south": b"Support records are kept for 14 days.\nRefund requests require an invoice.",
}
# Integer micro-USD per operation at illustrative local rates.
RATES = {"retrieve": 2, "decide": 1, "respond": 3}


def run(prompt=DEFAULT_PROMPT, *, tenant="north", review="pending", budget=6):
    if tenant not in HANDBOOK or review not in ("pending", "approve", "reject"):
        raise ValueError("Unknown tenant or review decision")
    if type(budget) is not int or budget < 0:
        raise ValueError("Budget must be a nonnegative integer in micro-USD")
    with TemporaryDirectory(prefix="factory-pilot-") as folder:
        return _workflow(Path(folder), prompt, tenant, review, budget)


def _workflow(folder, prompt, tenant, review, budget):
    scope = (tenant, "support")
    owner = Principal(*scope, "operator", "operator")
    librarian = Principal(*scope, "librarian", "viewer")
    mobile_scope = (*scope, "support-user")
    book = AssuranceBook(folder / "assurance.db")
    book.bootstrap(*scope, owner.user)
    book.enroll(owner, librarian.user)
    mobile = MobileState(folder / "mobile.db")
    plane = ControlPlane(folder / "control.db", secrets.token_bytes(32), clock=lambda: 100)
    plane.register(scope, owner.user, "local")
    release = plane.publish(scope, owner.user, {"version": "pilot-v1", "features": {"rag": True}})
    manifest = plane.route(scope, owner.user, release, expected=None)
    trace = []
    result = {"tenant": tenant, "app": scope[1], "release": release, "prompt": prompt,
              "answer": None, "citation": None, "trace": trace, "budget_micro_usd": budget}
    mobile.append(mobile_scope, "started", "Support request received")

    def finish(status):
        mobile.append(mobile_scope, "complete", status)
        return {**result, "status": status, "modeled_micro_usd": book.total(owner),
                "mobile_events": mobile.resume(mobile_scope)}

    def charge(stage, parent):
        book.meter(owner, stage, parent, stage, 1, RATES[stage])

    reason = guard(prompt)
    if reason:
        trace.append({"stage": "guard", "reason": reason})
        return finish("blocked")
    if sum(RATES.values()) > budget:
        trace.append({"stage": "budget", "reason": "maximum run cost exceeds admission budget"})
        return finish("budget_exceeded")

    raw = HANDBOOK[tenant]
    passages = {str(p.line): p for p in parse_passages("support-handbook", raw, permitted=True)}
    index = IndexReleases(folder / "index.db")
    revision = index.stage([{"id": key, "text": p.text} for key, p in passages.items()], vector=True)
    index.activate(revision, expected=None)
    grant = book.delegate(owner, librarian.user, "library", "read", revision, 60, 100)

    def execute(agent, dependencies):
        if agent == "researcher":
            if not book.authorized(librarian, grant, "library", "read", revision, 101):
                raise PermissionError("Retrieval delegation expired")
            charge("retrieve", None)
            key = index.lookup(prompt, revision=revision) if manifest["features"]["rag"] else None
            trace.append({"stage": "retrieve", "agent": agent, "index": revision,
                          "passage": key, "authority": "read this index revision"})
            return passages.get(key)
        evidence = dependencies["researcher"]
        if evidence is None:
            return None
        route = generate(["evidence"], 1)[0]
        verified = raw[evidence.start:evidence.end].decode() == evidence.text
        charge("decide", "retrieve")
        trace.append({"stage": "decide", "agent": agent, "routing_tokens": route,
                      "source_bytes_verified": verified})
        if route != ["check"] or not verified:
            return None
        return evidence

    verified = run_team({"researcher": [], "assistant": ["researcher"]}, execute, budget=2)["assistant"]
    if verified is None:
        return finish("insufficient_evidence")
    ticket = "reply-review"
    plane.create_case(scope, ticket, "assistant", "reviewer", "Release verified support reply", 60)
    if review != "pending":
        decision = "approved" if review == "approve" else "rejected"
        plane.advance_case(scope, ticket, "reviewer", decision, "Local reviewer fixture selected " + decision)
    approval = plane.case(scope, ticket)
    trace.append({"stage": "review", "reviewer": approval["reviewer"], "decision": approval["status"]})
    if approval["status"] != "approved":
        return finish(approval["status"])
    result["citation"] = asdict(verified)
    result["answer"] = f"{verified.text} [{verified.source}, line {verified.line}]"
    charge("respond", "decide")
    mobile.append(mobile_scope, "response", result["answer"])
    plane.advance_case(scope, ticket, "assistant", "resolved")
    trace.append({"stage": "respond", "agent": "assistant", "case": ticket})
    return finish("delivered")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("prompt", nargs="?", default=DEFAULT_PROMPT)
    parser.add_argument("--tenant", choices=HANDBOOK, default="north")
    parser.add_argument("--review", choices=("pending", "approve", "reject"), default="pending")
    parser.add_argument("--budget-micro-usd", type=int, default=6, help="modeled per-run admission cap")
    args = parser.parse_args()
    print(json.dumps(run(args.prompt, tenant=args.tenant, review=args.review,
                         budget=args.budget_micro_usd), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
