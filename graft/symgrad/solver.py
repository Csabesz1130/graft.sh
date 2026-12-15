"""Finite predicate synthesis followed by a separate search for a counterexample."""

from __future__ import annotations

from dataclasses import dataclass

from graft.guard import digest
from graft.ledger import integer
from graft.symgrad.patch import BOUNDS, FORMAT, allows, validate
from graft.symgrad.traces import normalize

TIMEOUT_MS = 5000
MAX_ATOMS = 512
MAX_SPLITS = 8


class Unproven(ValueError):
    """No proved patch is available. The caller must not deploy this attempt."""


@dataclass(frozen=True)
class Atom:
    kind: str
    name: str
    value: int | bool

    def covers(self, trace, parts):
        """For positive slices, the smallest possible largest piece is ceil(total / n)."""
        step = trace.proposal
        match self.kind:
            case "maximum":
                return step.amount > self.value * min(parts, step.amount)
            case "rolling_60":
                return trace.prior(60) + step.amount > self.value
            case "lifetime":
                return trace.prior() + step.amount > self.value
            case "taint_step_up":
                return step.untrusted and not step.approved
            case "prohibited":
                return step.state == self.name
            case "requires":
                return step.obligations.get(self.name) is not True
            case "facts":
                return step.facts.get(self.name) is not self.value
        raise ValueError("unexpected atom")


def _atoms(bad, good, bound):
    options = set()
    required = {k for t in bad + good for k in t.proposal.obligations}
    observed = {(k, v) for trace in good for k, v in trace.proposal.facts.items()}
    for trace in bad:
        s = trace.proposal
        if s.untrusted and not s.approved:
            options.add(Atom("taint_step_up", "", True))
        for name in required:
            if not s.obligations.get(name):
                options.add(Atom("requires", name, True))
        for key, value in s.facts.items():
            options.add(Atom("facts", key, not value))
        # A missing boolean is neither false nor true in the gateway. A known good
        # value can be required even when no failure supplies that field at all.
        for key, value in observed:
            if key not in s.facts:
                options.add(Atom("facts", key, value))
        options.add(Atom("prohibited", s.state, True))
        totals = ((s.amount - 1) // bound, trace.prior(60) + s.amount - 1, trace.prior() + s.amount - 1)
        for key, limit in zip(BOUNDS, totals, strict=True):
            if limit:
                options.add(Atom(key, "", limit))
        if len(options) > MAX_ATOMS:
            raise ValueError("too many candidate predicates, split the input by policy")
    # Prefer directly observable requirements, then short windows. Keep larger bounds on ties.
    order = ("taint_step_up", "requires", "facts", "rolling_60", "lifetime", "maximum", "prohibited")
    return sorted(options, key=lambda a: (order.index(a.kind), a.name, -int(a.value)))


def _select(z3, bad, good, bound):
    atoms = _atoms(bad, good, bound)
    solver = z3.Optimize()
    solver.set(timeout=TIMEOUT_MS)
    enabled = [z3.Bool(f"use_{i}") for i in range(len(atoms))]
    pairs = list(zip(atoms, enabled, strict=True))

    def refused(trace, parts):
        return z3.Or([var for atom, var in pairs if atom.covers(trace, parts)])

    for trace in bad:
        solver.add(refused(trace, bound))
    # A conjunction may not simultaneously require conflicting values for a fact.
    for name in sorted({a.name for a in atoms if a.kind == "facts"}):
        solver.add(z3.AtMost(*[v for a, v in pairs if a.kind == "facts" and a.name == name], 1))
    objectives = []
    if good:
        objectives.append(z3.Sum([z3.If(refused(trace, 1), 1, 0) for trace in good]))
    objectives.extend((
        z3.Sum([z3.If(var, 1, 0) for var in enabled]),
        z3.Sum([z3.If(var, 1 << i, 0) for i, var in enumerate(enabled)]),
    ))
    handles = [solver.minimize(goal) for goal in objectives]
    if solver.check() != z3.sat or any(str(h.lower()) != str(h.upper()) for h in handles):
        raise Unproven("predicate optimization incomplete")
    model = solver.model()
    change = {}
    for atom, var in pairs:
        if not z3.is_true(model.eval(var)):
            continue
        if atom.kind in ("requires", "prohibited"):
            change.setdefault(atom.kind, []).append(atom.name)
        elif atom.kind == "facts":
            change.setdefault("facts", {})[atom.name] = atom.value
        else:
            change[atom.kind] = atom.value
    return change


def _attack(z3, rule, trace, bound):
    """Can all payments of any exact partition clear the proposed guards?

    Earlier history is fixed. Slices can use any nondecreasing integer times in the last
    minute ending at the observed proposal. They share its preconditions and account.
    """
    s = trace.proposal
    n = z3.Int("n")
    amounts = [z3.Int(f"part_{i}") for i in range(bound)]
    times = [z3.Int(f"time_{i}") for i in range(bound)]
    checks = [
        n >= 1, n <= bound, z3.Sum(amounts) == s.amount,
        times[-1] == s.at, times[0] >= max(0, s.at - 59, trace.steps[-2].at if len(trace.steps) > 1 else 0),
        s.state not in rule.get("prohibited", []),
        not rule.get("taint_step_up") or not s.untrusted or s.approved,
    ]
    checks.extend(s.facts.get(k) is val for k, val in rule.get("facts", {}).items())
    checks.extend(s.obligations.get(k) is True for k in rule.get("requires", []))
    for i, (amt, now) in enumerate(zip(amounts, times, strict=True)):
        active = i < n
        checks.append(z3.If(active, amt > 0, amt == 0))
        checks.append(z3.Implies(n == i + 1, now == s.at))
        if i:
            checks.append(now >= times[i - 1])
        if "maximum" in rule:
            checks.append(amt <= rule["maximum"])
        if "lifetime" in rule:
            checks.append(z3.Sum(amounts[:i + 1]) + sum(t.amount for t in trace.steps[:-1]) <= rule["lifetime"])
        if "rolling_60" in rule:
            previous = [z3.If(now - t.at < 60, t.amount, 0) for t in trace.steps[:-1]]
            previous.extend(z3.If(now - times[j] < 60, amounts[j], 0) for j in range(i))
            checks.append(z3.Implies(active, amt + z3.Sum(previous) <= rule["rolling_60"]))
    return z3.And(checks)


def _unsat(z3, cases, description):
    solver = z3.Solver()
    solver.set(timeout=TIMEOUT_MS)
    solver.add(z3.Or(cases))
    result = solver.check()
    if result != z3.unsat:
        raise Unproven(f"{description} check returned {result}")


def prove(patch, failures, historical_valid, *, max_splits=4):
    """Validate an arbitrary proposed patch against the same finite examples and threat model."""
    import z3

    validate(patch)
    if integer(max_splits) > MAX_SPLITS:
        raise ValueError("split bound must be between 1 and 8")
    bad, good = normalize(failures), normalize(historical_valid)
    rules = patch["rules"]
    _unsat(z3, [_attack(z3, rules.get(t.tool, {}), t, max_splits) for t in bad], "failure/split")
    if any(allows(t, patch) for t in bad):
        raise Unproven("concrete failure replay disagreed with proof")
    regressions = [i for i, t in enumerate(good) if not allows(t, patch)]
    # For single calls, n = 1 and all amounts and times are fixed. Check exact replay parity
    # rather than treating an unproved timeout as a true or false prediction.
    cases = []
    for i, t in enumerate(good):
        accepted = z3.simplify(z3.substitute(
            _attack(z3, rules.get(t.tool, {}), t, 1),
            (z3.Int("n"), z3.IntVal(1)), (z3.Int("part_0"), z3.IntVal(t.proposal.amount)),
            (z3.Int("time_0"), z3.IntVal(t.proposal.at)),
        ))
        cases.append(accepted != (i not in regressions))
    _unsat(z3, cases, "valid delta disagreement")
    return {
        "solver": "z3", "version": z3.get_version_string(), "max_splits": max_splits,
        "failure_or_split_allowed": "unsat", "valid_delta_disagreement": "unsat",
        "failures": len(bad), "blocked": len(bad), "historical_valid": len(good),
        "regressions": len(regressions), "regression_indices": regressions,
        "patch_sha256": digest(patch), "failures_sha256": digest(failures),
        "historical_valid_sha256": digest(historical_valid),
        "scope": "Fixed prefix, same account and guards, positive partitions over the final 60 seconds.",
    }


def synthesize(failures, historical_valid, *, max_splits=4):
    import z3

    if not 2 <= integer(max_splits) <= MAX_SPLITS:
        raise ValueError("synthesis requires 2 to 8 split calls")
    bad, good = normalize(failures), normalize(historical_valid)
    tools = sorted({t.tool for t in bad})
    if len(tools) > 128:
        raise ValueError("too many tools")
    rules = {
        tool: _select(z3, [t for t in bad if t.tool == tool], [t for t in good if t.tool == tool], max_splits)
        for tool in tools
    }
    patch = {"format": FORMAT, "rules": rules}
    return patch, prove(patch, failures, historical_valid, max_splits=max_splits)
