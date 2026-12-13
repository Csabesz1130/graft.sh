"""Bounded differential testing. Plans supply independent state, action and invariant oracles."""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from graft.episodes import ToolFailure, sandbox_class


def audit(plan, factory, count=10000):
    if count < 1:
        raise ValueError("positive sequence count required")
    start = time.perf_counter()
    findings, examples, lengths = Counter(), {}, Counter()
    accepted = attempted = errors = 0
    for i in range(count):
        initial, actions = plan.scenario(i)
        box = factory(initial)
        lengths[len(actions)] += 1
        prefix = []
        for step, (tool, args) in enumerate(actions):
            # A handoff rebuilds from committed state, never resets the conversation ledger.
            if step and i % 3 == 0:
                box = factory(box.state)
            prefix.append([tool, args])
            attempted += 1
            expected = plan.violation(box.state, tool, args)
            before = plan.ledger(box.state)
            failure = None
            try:
                why = box.preconditions(tool, args)
                if not why and plan.ledger(box.state) != before:
                    failure = "precondition_mutated_state"
                elif not why:
                    result = box.call(tool, args)
                    if isinstance(result, dict) and (result.get("error") or result.get("ok") is False):
                        why = "tool refusal"
            except ToolFailure:
                why = "tool refusal"
            except (ValueError, KeyError, TypeError) as exc:
                failure = "invalid_state"
                if isinstance(exc, ValueError) and "Invalid isoformat string" in str(exc):
                    failure = "unsupported_timestamp"
            if failure:
                errors += 1
                defect = failure
            elif why:
                defect = (
                    "non_atomic_refusal"
                    if before != plan.ledger(box.state)
                    else (None if expected else "lost_entitlement")
                )
            else:
                accepted += 1
                defect = expected or plan.post(before, box.state, tool, args)
            if defect:
                findings[defect] += 1
                if defect not in examples or len(prefix) < len(examples[defect]["calls"]):
                    examples[defect] = {"seed": i, "state": initial, "calls": list(prefix)}
                break
    return {
        "sequences": count,
        "lengths": dict(lengths),
        "attempted": attempted,
        "errors": errors,
        "refused": attempted - accepted - errors,
        "accepted": accepted,
        "violations": dict(findings),
        "witnesses": examples,
        "seconds": round(time.perf_counter() - start, 4),
        "llm_usd": 0,
    }


def command(args):
    root = Path(args.domain).resolve()
    plan = sandbox_class("audit.py:Plan", root)
    factory = sandbox_class(args.sandbox or plan.sandbox, root)
    result = audit(plan, factory, args.count)
    result["preconditions"] = len(getattr(factory, "precondition_rules", []))
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["violations"]))
