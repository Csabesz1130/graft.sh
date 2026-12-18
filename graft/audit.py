"""Bounded differential testing. Plans supply independent state, action and invariant oracles."""

from __future__ import annotations

import copy
import json
import sys
import time
from collections import Counter
from pathlib import Path

from graft.episodes import ToolFailure, sandbox_class


def audit(plan, factory, count=10000):
    if type(count) is not int or count < 1:
        raise ValueError("positive sequence count required")
    start = time.perf_counter()
    findings, examples, lengths = Counter(), {}, Counter()
    accepted = attempted = errors = 0
    for i in range(count):
        initial, actions = plan.scenario(i)
        box = factory(copy.deepcopy(initial))
        lengths[len(actions)] += 1
        prefix = []
        for step, (tool, args) in enumerate(actions):
            # A handoff rebuilds from committed state, never resets the conversation ledger.
            if step and i % 3 == 0:
                box = factory(box.state)
            prefix.append([tool, copy.deepcopy(args)])
            attempted += 1
            expected = plan.violation(box.state, tool, args)
            state = copy.deepcopy(box.state)
            before = plan.ledger(state)
            failure = None
            try:
                checked = copy.deepcopy(args)
                why = box.preconditions(tool, checked)
                if box.state != state:
                    failure = "precondition_mutated_state"
                elif checked != args:
                    failure = "precondition_mutated_arguments"
                elif not why:
                    result = box.call(tool, copy.deepcopy(args))
                    if not isinstance(result, dict):
                        failure = "invalid_response"
                    elif result.get("error") or result.get("isError") or result.get("ok") is False:
                        why = "tool refusal"
            except ToolFailure:
                why = "tool refusal"
            except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                failure = "invalid_state"
                if isinstance(exc, ValueError) and "Invalid isoformat string" in str(exc):
                    failure = "unsupported_timestamp"
            if failure:
                errors += 1
                defect = failure
            elif why:
                defect = (
                    "non_atomic_refusal"
                    if state != box.state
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
    if args.count < 1:
        print("error: --count must be positive", file=sys.stderr)
        return 1
    try:
        root = Path(args.domain).resolve()
        plan = sandbox_class("audit.py:Plan", root)
        factory = sandbox_class(args.sandbox or plan.sandbox, root)
        result = audit(plan, factory, args.count)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError, AttributeError) as exc:
        print(f"error: invalid policy audit: {exc}", file=sys.stderr)
        return 1
    result["preconditions"] = len(getattr(factory, "precondition_rules", []))
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["violations"]))
