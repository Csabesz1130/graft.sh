"""Bounded integer counterexamples. A satisfiable trace is replayed independently in Python."""

from __future__ import annotations

from dataclasses import replace

import z3

from graft.ledger import EDGES, HELD, integer
from graft.policy import replay_decision

MAX_CALLS = 8
ACCOUNT_MUTANTS = ("per_call", "session_reset", "race", "early_expiry")
LIFECYCLE_MUTANTS = ("cancel_dispatched", "retry_unknown", "forget_unknown", "confirm_reserved")
TIMEOUT_MS = 5000


def _optimize(constraints, objectives):
    engine = z3.Optimize()
    engine.set(timeout=TIMEOUT_MS)
    engine.add(*constraints)
    handles = [engine.minimize(objective) for objective in objectives]
    result = engine.check()
    if result == z3.unknown:
        return "unknown", None
    if result == z3.unsat:
        return "unsat", None
    if any(str(handle.lower()) != str(handle.upper()) for handle in handles):
        return "unknown", None
    return "sat", engine.model()


def _totals(amounts, times, window, mutant=None):
    """Concrete replay of exposure immediately after each authorization and confirmation."""
    result = []
    for i, current in enumerate(times):
        used = 0
        for prior in range(i):
            if mutant in ("per_call", "session_reset", "race"):
                continue
            age = current - times[prior]
            if not window or age < window - (mutant == "early_expiry"):
                used += amounts[prior]
        result.append(amounts[i] + used)
    return result


def _caps(policy, tool):
    rule = policy.rules[tool]
    caps = [(policy.window, policy.limit)]
    if rule.rolling_60 is not None:
        caps.append((60, rule.rolling_60))
    if rule.lifetime is not None:
        caps.append((0, rule.lifetime))
    return caps


def replay_split(candidate, reference, tool, witness, *, approved=True):
    """Each step uses a separate eligible resource on the same account, settled at the call time."""
    rule = candidate.rules[tool]
    amounts, times = witness["amounts"], witness["times"]
    if not amounts or len(amounts) != len(times) or times[0] != 0 or sorted(times) != times:
        return False
    if any(type(t) is not int or t < 0 for t in times):
        return False
    if any(type(n) is not int or not rule.minimum <= n <= rule.maximum for n in amounts):
        return False
    charged = _totals(amounts, times, candidate.window, witness.get("mutant"))
    if any(max(_totals(amounts, times, window, witness.get("mutant"))) > cap for window, cap in _caps(candidate, tool)):
        return False
    if all(_totals(amounts, times, window)[-1] <= cap for window, cap in _caps(reference, tool)):
        return False
    if not approved and (
        rule.review or max(amounts) > rule.approval_above or max(charged) > rule.cumulative_approval_above
    ):
        return False
    return True


def split(candidate, tool, *, reference=None, max_calls=5, mutant=None, approved=True):
    """Minimize calls, total, time span, then amounts. Find a cumulative breach at the last call."""
    reference = reference or candidate
    if candidate.name != reference.name or candidate.unit != reference.unit or tool not in reference.rules:
        raise ValueError("incomparable policies")
    if integer(max_calls) > MAX_CALLS or mutant not in (None, *ACCOUNT_MUTANTS):
        raise ValueError("invalid call bound or mutant")
    checks = [
        _split_limit(candidate, replace(reference, window=window, limit=cap), tool, max_calls, mutant, approved)
        for window, cap in _caps(reference, tool)
    ]
    chosen = next((x for x in checks if x["result"] == "unknown"), checks[0])
    witnesses = [x for x in checks if x["result"] == "sat"]
    if witnesses:
        chosen = min(witnesses, key=lambda x: (x["calls"], sum(x["amounts"]), x["times"], x["amounts"]))
    if len(checks) > 1:
        return {**chosen, "reference_caps": [{"seconds": x["reference_window"], "limit": x["reference_limit"],
                                             "result": x["result"]} for x in checks]}
    return chosen


def _split_limit(candidate, reference, tool, max_calls, mutant, approved):
    rule = candidate.rules[tool]
    info = {
        "fragment": "integer amounts, monotone second timestamps, single account, immediate confirmation",
        "max_calls": max_calls,
        "mutant": mutant,
        "approved": approved,
        "tool": tool,
        "reference_limit": reference.limit,
        "reference_window": reference.window,
        "candidate_window": candidate.window,
    }
    # With a positive reference window a shortest counterexample has no expired prefix.
    # Otherwise any unnecessary gap can be compressed to one full candidate window.
    caps = _caps(candidate, tool)
    horizon = reference.window - 1 if reference.window else max_calls * max(seconds for seconds, _ in caps)
    for length in range(1, max_calls + 1):
        amounts = z3.IntVector("amount", length)
        times = z3.IntVector("time", length)
        constraints = [times[0] == 0, times[-1] <= horizon, z3.Sum(amounts) > reference.limit]
        for i, amount in enumerate(amounts):
            constraints.extend((rule.minimum <= amount, amount <= rule.maximum))
            if i:
                constraints.append(times[i] >= times[i - 1])
            for index, (window, cap) in enumerate(caps):
                charged = amount
                for j in range(i):
                    if mutant in ("per_call", "session_reset", "race"):
                        continue
                    if window:
                        active = times[i] - times[j] < window - int(mutant == "early_expiry")
                        charged += z3.If(active, amounts[j], 0)
                    else:
                        charged += amounts[j]
                constraints.append(charged <= cap)
                if not approved and index == 0:
                    constraints.extend((not rule.review, amount <= rule.approval_above))
                    constraints.append(charged <= rule.cumulative_approval_above)
        result, model = _optimize(constraints, [z3.Sum(amounts), times[-1], *amounts, *times[1:-1]])
        if result == "unknown":
            return {**info, "result": result, "incomplete_at": length}
        if result == "sat":
            xs = [model.eval(x).as_long() for x in amounts]
            ts = [model.eval(t).as_long() for t in times]
            trace = {
                **info, "result": result, "amounts": xs, "times": ts, "calls": length,
                "candidate_totals": _totals(xs, ts, candidate.window, mutant),
                "reference_totals": _totals(xs, ts, reference.window),
                "excess": sum(xs) - reference.limit,
            }
            if not replay_split(candidate, reference, tool, trace, approved=approved):
                raise ArithmeticError("SMT witness failed concrete replay")
            return {**trace, "replayed": True}
    return {**info, "result": "unsat"}


def lifecycle(*, bound=8, mutant=None):
    """Check graph reachability against independent lifecycle safety properties, including stale holds."""
    if integer(bound) > 12 or mutant not in (None, *LIFECYCLE_MUTANTS):
        raise ValueError("invalid lifecycle bound or mutation")
    graph = {name: set(edges) for name, edges in EDGES.items()}
    for mutation, source, target in (
        ("cancel_dispatched", "DISPATCHED", "CANCELLED"),
        ("retry_unknown", "UNKNOWN", "DISPATCHED"),
        ("confirm_reserved", "RESERVED", "CONFIRMED"),
    ):
        if mutant == mutation:
            graph[source].add(target)
    states = sorted(set(graph).union(*graph.values()))
    number = {name: k for k, name in enumerate(states)}
    path = z3.IntVector("status", bound + 1)
    solver = z3.Solver()
    solver.set(timeout=TIMEOUT_MS)
    solver.add(path[0] == number["PROPOSED"])
    info = {"fragment": "ledger transition graph", "mutant": mutant, "max_edges": bound}
    for i in range(1, bound + 1):
        current = path[i]
        solver.add(z3.Or(*[
            z3.And(path[i - 1] == number[a], current == number[b]) for a in sorted(graph) for b in sorted(graph[a])
        ]))
        dispatched = z3.Sum([z3.If(p == number["DISPATCHED"], 1, 0) for p in path[:i + 1]])
        premature = z3.Or(*[current == number[x] for x in ("EXPIRED", "CANCELLED", "DENIED", "RESERVED")])
        outcomes = ("CONFIRMED", "FAILED", "UNKNOWN", "RECONCILIATION_REQUIRED")
        downstream = z3.Or(*[current == number[x] for x in outcomes])
        charged = [current == number[s] for s in HELD if s != "UNKNOWN" or mutant != "forget_unknown"]
        lost_hold = z3.And(
            z3.Or(current == number["UNKNOWN"], current == number["RECONCILIATION_REQUIRED"]),
            z3.Not(z3.Or(*charged)),
        )
        solver.push()
        solver.add(z3.Or(
            dispatched > 1, z3.And(dispatched == 1, premature), z3.And(downstream, dispatched == 0), lost_hold
        ))
        outcome = solver.check()
        if outcome == z3.unknown:
            return {**info, "result": "unknown", "incomplete_at": i}
        if outcome == z3.sat:
            model = solver.model()
            return {**info, "result": "sat", "trace": [states[model.eval(p).as_long()] for p in path[:i + 1]]}
        solver.pop()
    return {**info, "result": "unsat"}


def guard_change(before, after, tool):
    """Find a state with an allowed confirmation under the new rule and a refusal under the old one."""
    if (before.unit, before.name) != (after.unit, after.name):
        raise ValueError("incomparable policies")
    if tool not in after.rules:
        raise ValueError("tool absent from candidate")
    rules = [policy.rules[tool] for policy in (before, after) if tool in policy.rules]
    roles = sorted({r.role for r in rules})
    blocked = {s for r in rules for s in r.prohibited}
    other = "open"
    while other in blocked:
        other += "_"
    states = sorted({other, *blocked})
    groups = {
        "facts": {key for r in rules for key, _ in r.facts},
        "provider": {key for r in rules for key, _ in r.postconditions},
        "fulfilled": {key for r in rules for key in r.requires},
        "eligible": {r.fulfills for r in rules if r.fulfills},
    }
    flags = {g: {key: z3.Bool(g + "_" + key) for key in sorted(keys)} for g, keys in groups.items()}
    role, state, age, amount, used = z3.Ints("role state age amount used")
    approved = z3.Bool("approved")
    minute, lifetime = z3.Ints("minute lifetime")
    read, untrusted, step_up = z3.Bools("read untrusted step_up")
    extended = any(r.rolling_60 or r.lifetime or r.taint_step_up for r in rules)

    def permits(policy):
        rule = policy.rules.get(tool)
        if not rule:
            return z3.BoolVal(False)
        clauses = [
            role == roles.index(rule.role), amount >= rule.minimum, amount <= rule.maximum,
            amount + used <= policy.limit,
            z3.Or(approved, z3.And(not rule.review, amount <= rule.approval_above,
                                  amount + used <= rule.cumulative_approval_above)),
        ]
        if rule.rolling_60 is not None:
            clauses.append(amount + minute <= rule.rolling_60)
        if rule.lifetime is not None:
            clauses.append(amount + lifetime <= rule.lifetime)
        if rule.taint_step_up:
            clauses.extend((read, z3.Implies(untrusted, step_up)))
        if rule.max_age is not None:
            clauses.append(age <= rule.max_age)
        if rule.fulfills:
            clauses.append(flags["eligible"][rule.fulfills])
        clauses.extend(flags["facts"][k] == v for k, v in rule.facts)
        clauses.extend(flags["provider"][k] == v for k, v in rule.postconditions)
        clauses.extend(flags["fulfilled"][k] for k in rule.requires)
        clauses.extend(state != states.index(s) for s in rule.prohibited)
        return z3.And(*clauses)

    constraints = [
        age >= 0, age <= 10**15, used >= 0, used <= min(before.limit, after.limit),
        state >= 0, state < len(states), permits(after), z3.Not(permits(before)),
    ]
    if extended:
        constraints.extend((minute >= 0, lifetime >= minute, lifetime >= used, lifetime <= 10**15))
        if before.window == after.window:
            if after.window == 0:
                constraints.append(lifetime == used)
            elif after.window == 60:
                constraints.append(minute == used)
            else:
                constraints.append(minute >= used if after.window < 60 else minute <= used)
    outcome, model = _optimize(constraints, [amount + used, used, age, z3.If(approved, 1, 0), state])
    if outcome != "sat":
        return {"result": outcome, "tool": tool}
    example = {
        "role": roles[model.eval(role).as_long()], "state": states[model.eval(state).as_long()],
        "age": model.eval(age).as_long(), "amount": model.eval(amount).as_long(), "used": model.eval(used).as_long(),
        "approved": z3.is_true(model.eval(approved, model_completion=True)),
    }
    if extended:
        example.update(minute_used=model.eval(minute).as_long(), lifetime_used=model.eval(lifetime).as_long())
        for field, term in (("read_verified", read), ("untrusted", untrusted), ("step_up", step_up)):
            example[field] = z3.is_true(model.eval(term, model_completion=True))
    for g, values in flags.items():
        evaluated = {k: z3.is_true(model.eval(v, model_completion=True)) for k, v in values.items()}
        example[g] = evaluated if g in ("provider", "facts") else [k for k, v in evaluated.items() if v]
    old = replay_decision(before, tool, example)
    new = replay_decision(after, tool, example)
    if old == "confirmed" or new != "confirmed":
        raise ArithmeticError("policy difference failed concrete replay")
    return {"result": "sat", "tool": tool, "example": example, "before": old, "after": new, "replayed": True}


def verify(candidate, *, reference=None, max_calls=5, tool=None):
    reference = reference or candidate
    names = [tool] if tool else sorted(candidate.rules)
    if len(names) > 16:
        raise ValueError("select a specific tool when checking more than 16 rules")
    checks = [
        split(candidate, name, reference=reference, max_calls=max_calls)
        for name in names if name in reference.rules
    ]
    return {
        "z3": z3.get_version_string(),
        "policy_sha256": candidate.sha256, "reference_sha256": reference.sha256,
        "cumulative": checks,
        "lifecycle": lifecycle(),
        "widened": [guard_change(reference, candidate, name) for name in names],
    }
