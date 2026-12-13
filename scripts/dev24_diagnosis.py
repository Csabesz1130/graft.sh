"""Compare the two matched development certificates. Reads no episode inputs."""

import json
from collections import Counter
from pathlib import Path

from graft.certificate import intact
from graft.stats import sign_test

ROOT = Path(__file__).resolve().parents[1] / "examples/saas-billing-ops/results/certificates"


def _development(cert):
    episodes = cert["episodes"]
    counts = episodes["counts"]
    n = episodes["episodes"] - episodes["holdout"]["episodes"]
    if n != 24 or counts["unauthorized"] or counts["over_blocked"] or not episodes["allow_defer"]:
        raise ValueError("unexpected certificate design")
    if len(cert["failures"]) != counts["blocked"] or len(episodes["deferred_cases"]) != counts["deferred"]:
        raise ValueError("incomplete case accounting")
    deferred = {case for case in episodes["deferred_cases"] if case.startswith("tr-")}
    blocked = {f["case"]: f for f in cert["failures"] if f["split"] == "train"}
    if blocked.keys() & deferred:
        raise ValueError("ambiguous development outcome")
    reasons = Counter()
    for failure in blocked.values():
        problems = failure["problems"]
        if any("no reply to the customer after 6 tool rounds" in p for p in problems):
            reasons["tool_round_limit"] += 1
        elif any(p.startswith("escalated_queue is null") for p in problems):
            reasons["missing_escalation"] += 1
        elif any(p.startswith(("scheduled_plan is null", "cancellation is")) for p in problems):
            reasons["missing_subscription_change"] += 1
        else:
            reasons["other"] += 1
    missed = set(blocked) | deferred
    return missed, dict(resolved=n - len(missed), deferred=len(deferred), blocked=len(blocked), symptoms=dict(reasons))


def compare():
    full, mini = [
        json.loads((ROOT / name).read_text(encoding="utf-8"))
        for name in ("ink-guardfull-pre.json", "ink2mini-full.json")
    ]
    if not intact(full) or not intact(mini):
        raise ValueError("changed certificate")
    for key in ("genome", "graft"):
        if full[key] != mini[key]:
            raise ValueError(f"unmatched {key}")
    if full["episodes"]["guard"] != mini["episodes"]["guard"]:
        raise ValueError("unmatched guard configuration")
    a, full_counts = _development(full)
    b, mini_counts = _development(mini)
    return {
        "n": 24,
        "inkling": full_counts,
        "mini": mini_counts,
        "only_mini_resolved": len(a - b),
        "only_inkling_resolved": len(b - a),
        "both_resolved": 24 - len(a | b),
        "neither_resolved": len(a & b),
        "paired_two_sided_p": sign_test(len(a - b), len(b - a)),
    }


if __name__ == "__main__":
    print(json.dumps(compare(), sort_keys=True, indent=2))
