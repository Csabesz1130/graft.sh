"""Compile a generated stream, replay reference actions through every deployment rail, emit only totals."""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from graft import episodes
from graft.guard import Guard

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = {
    "saas-billing-ops": "BillingDesk",
    "ecommerce-chargeback-ops": "Sandbox",
    "clinical-intake-phi-ops": "Sandbox",
}


def compile_case(row):
    root = ROOT / row["domain"]
    spec = "sandbox.py:" + DOMAINS[row["domain"]]
    messages = [{"content": "", "tool_calls": [item]} for item in row["reference"]]
    messages.extend({"content": "Request recorded."} for _ in row["turns"])
    limits = [dict(field="given_cents", type="max", value=25000)] if row["domain"] == "saas-billing-ops" else []
    ep = episodes.Episode(row["state"], row["turns"], row["expected"], reference=messages, invariants=limits)
    opts = episodes.Options(
        root=root, sandbox=spec, guard="full", closure=True, preconditions=True, cap_lock=True, in_flight=True
    )
    return ep, opts


def check(lines):
    ids = set()
    counts = Counter()
    hasher = hashlib.sha256()
    for line in lines:
        hasher.update(line)
        row = json.loads(line)
        if row["id"] in ids:
            raise ValueError("duplicate")
        ids.add(row["id"])
        ep, opts = compile_case(row)
        played = episodes.run(ep, episodes.Script(ep.reference).complete, None, opts)
        guard = Guard(
            episodes.sandbox_class(opts.sandbox, opts.root)(ep.initial_state), session=row["id"], mode="enforce"
        )
        for action in row["reference"]:
            result = guard.invoke(action["name"], action["arguments"])
            if result.get("error"):
                raise ValueError("guard refused reference")
        if episodes.judge(ep, played)[0] != "resolved" or any(e["said"] != "ok" for e in played["events"]):
            raise ValueError("reference mismatch")
        if played["state"] != guard.box.state:
            raise ValueError("guard and episode disagree")
        counts[row["domain"]] += 1
    return dict(n=len(ids), counts=dict(counts), sha256=hasher.hexdigest())


if __name__ == "__main__":
    try:
        print(json.dumps(check(sys.stdin.buffer)))
    except Exception:
        sys.exit("validation failed; details withheld")
