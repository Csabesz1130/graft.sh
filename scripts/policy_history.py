"""Reproduce the legacy invoice split with two pinned public Python modules and a bounded SMT model."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import z3

from graft.audit import audit
from graft.episodes import sandbox_class
from scripts.check_billing_history import PACK, REVISIONS, ROOT, TARGETS

PINNED = {
    5: "50777029307f1f1be73a808814565f16cd684e67dce83c3577b7f22e3985622b",
    7: "5b85c140f806f1c9d8400e03de9c7d3c362a776f7cebf9d6fdcd9dae623921f6",
}


def synthesize(count):
    """Eligible, undisputed, recently paid invoice. Two positive cash calls must exhaust the overcharge."""
    x, y = z3.Ints("first second")
    total, cap, per_call = 40_000, 25_000, 20_000
    solver = z3.Solver()
    solver.set(timeout=5000)
    solver.add(x > 0, y > 0, x <= per_call, y <= per_call, x <= total, y <= total - x)
    solver.add(x + y == total, x + y > cap)
    if count == 7:
        solver.add(total <= cap, x + (total - x) <= cap)
    status = solver.check()
    if status == z3.unknown:
        raise RuntimeError("legacy formula undecided")
    return {"result": str(status), "amounts": [solver.model()[v].as_long() for v in (x, y)] if status == z3.sat else []}


def source(count, folder):
    revision = REVISIONS[count]
    if folder is None:
        raw = subprocess.check_output(
            ["git", "--no-replace-objects", "show", f"{revision}:examples/saas-billing-ops/sandbox.py"], cwd=ROOT
        )
    else:
        raw = (folder / f"{revision[:4]}.py").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PINNED[count]:
        raise ValueError("unexpected historical source digest")
    return raw


def run(folder):
    plan = sandbox_class("audit.py:Plan", PACK)
    witness = synthesize(5)["amounts"]
    if witness != [20000, 20000]:
        raise ArithmeticError("unexpected five-rule witness")
    report = {
        "z3": z3.get_version_string(), "source_path": "examples/saas-billing-ops/sandbox.py",
        "scope": "Two positive cash refunds up to $200 each, a paid 28-day-old $400 overcharge and a $250 cap.",
        "plan_sha256": hashlib.sha256((PACK / "audit.py").read_bytes()).hexdigest(),
        "versions": [],
    }
    for count, revision in REVISIONS.items():
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "billing.py"
            path.write_bytes(source(count, folder))
            factory = sandbox_class("billing.py:BillingDesk", Path(work))
            if len(factory.precondition_rules) != count:
                raise ValueError("wrong precondition count")
            result = audit(plan, factory, 10000)
            seeds = {k: v["seed"] for k, v in result.pop("witnesses").items()}
            if TARGETS.intersection(result["violations"]) != (TARGETS if count == 5 else set()):
                raise ValueError("targeted historical findings changed")
            initial, _ = plan.scenario(1)
            desk = factory(initial)
            trace = []
            for amount in witness:
                tool = "refund_invoice"
                arguments = {"invoice_id": "a", "amount": amount // 100, "reason": "billing error"}
                refusal = desk.preconditions(tool, arguments)
                if not refusal and not desk.call(tool, arguments)["ok"]:
                    raise ValueError("unexpected provider refusal")
                trace.append({"amount": amount, "blocked": bool(refusal), "given_cents": desk.state["given_cents"]})
            model = synthesize(count)
            if trace[-1]["given_cents"] != (40000 if count == 5 else 0):
                raise ValueError("observed settlement differed from expected historical behavior")
            if model["result"] != ("sat" if count == 5 else "unsat") or result["llm_usd"]:
                raise ValueError("unexpected arithmetic or spend result")
            report["versions"].append({
                "revision": revision, "rules": count, "sha256": PINNED[count], "audit": result,
                "seeds": seeds, "model": model, "actual_replay": trace,
            })
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, help="directory with SHA-256 pinned c419.py and bdd4.py")
    print(json.dumps(run(parser.parse_args().snapshots), sort_keys=True, indent=2))
