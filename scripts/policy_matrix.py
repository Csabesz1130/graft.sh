"""Measure differential test sensitivity on 25 explicit policy edits. Distinguish survivors from unknowns."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import z3

from graft import policy, smt

LAB = Path("examples/policy-lab.json")


def weakenings(base):
    for field, value in (("limit", 25001), ("window_seconds", 29)):
        yield field, "refund", {**base, field: value}, "account"
    rule = base["rules"]["refund"]

    def replace(name, source):
        return {**base, "rules": {**base["rules"], name: source}}

    for field, value in (
        ("minimum", 1), ("maximum", 10001), ("approval_above", 6001),
        ("cumulative_approval_above", 15001), ("max_age", 121),
    ):
        yield field, "refund", replace("refund", {**rule, field: value}), "decision"
    for field in ("max_age", "fulfills"):
        yield "remove_" + field, "refund", replace("refund", {k: v for k, v in rule.items() if k != field}), "decision"
    for group in ("facts", "prohibited", "requires", "postconditions"):
        for key in rule[group]:
            weaker = copy.deepcopy(rule)
            if isinstance(weaker[group], list):
                weaker[group].remove(key)
            else:
                del weaker[group][key]
            yield f"remove_{group}_{key}", "refund", replace("refund", weaker), "decision"
    for field, value in (("maximum", 12001), ("review", False)):
        changed = replace("manual", {**base["rules"]["manual"], field: value})
        yield "manual_" + field, "manual", changed, "decision"
    yield "add_tool", "credit", replace("credit", {"role": "support", "maximum": 100}), "decision"


def check(before, after, tool, kind, bound):
    if kind == "account":
        return smt.split(after, tool, reference=before, max_calls=bound)
    return smt.guard_change(before, after, tool)


def run():
    data = policy.read_policy(LAB)
    baseline = policy.compile_policy(data)
    controls = {
        "no_change": smt.verify(baseline, max_calls=5),
        "version_only": smt.verify(policy.compile_policy({**data, "version": 2}), reference=baseline),
        "stricter": smt.verify(policy.compile_policy({**data, "version": 2, "limit": 24000}), reference=baseline),
    }
    for result in controls.values():
        for item in [*result["cumulative"], *result["widened"], result["lifecycle"]]:
            if item["result"] != "unsat":
                raise ValueError("false positive or unknown on control")
    rows = []
    for name, tool, spec, kind in weakenings(data):
        mutant = policy.compile_policy({**spec, "version": 2})
        shallow = check(baseline, mutant, tool, kind, 2)
        result = check(baseline, mutant, tool, kind, 5) if kind == "account" else shallow
        rows.append({
            "name": name, "fragment": kind, "sha256": mutant.sha256, "tool": tool,
            "at_two_calls": shallow["result"], "evidence": result,
            "killed": result["result"] == "sat" and result["replayed"],
        })
    if len(set(r["sha256"] for r in rows)) != 25 or len(rows) != 25:
        raise ValueError("unexpected mutation set")
    killed = sum(row["killed"] for row in rows)
    return {
        "z3": z3.get_version_string(), "mutants": len(rows), "killed": killed,
        "rate": killed / len(rows), "survived": [r["name"] for r in rows if not r["killed"]],
        "unknown": [r["name"] for r in rows if r["evidence"]["result"] == "unknown"],
        "two_call_kills": sum(row["at_two_calls"] == "sat" for row in rows),
        "two_call_misses": [r["name"] for r in rows if r["at_two_calls"] != "sat"],
        "controls": controls, "cases": rows,
        "transition_faults": [smt.lifecycle(mutant=x) for x in smt.LIFECYCLE_MUTANTS],
        "account_faults": [smt.split(baseline, "refund", mutant=x) for x in smt.ACCOUNT_MUTANTS],
        "sha256": {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in
                   (str(LAB), "graft/policy.py", "graft/smt.py", "scripts/policy_matrix.py")},
        "scope": "A designed synthetic set, no estimate of production fault recall. Decision checks use one pre-state.",
    }


if __name__ == "__main__":
    report = run()
    print(json.dumps(report, indent=2, sort_keys=True))
    raise SystemExit(int(bool(report["survived"])))
