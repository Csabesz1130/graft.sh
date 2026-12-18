"""Concrete replay of bounded account traces. No solver or provider is needed."""

from __future__ import annotations

from graft.guard import canonical

MAX_CALLS = 8
ACCOUNT_MUTANTS = ("per_call", "session_reset", "race", "early_expiry")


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


def replay(candidate, reference, trace):
    """Recompute a solver witness under supplied policies, treating the entire trace as untrusted.

    This checks the arithmetic of a concrete cumulative breach. It authenticates neither
    a solver run nor a policy issuer. Only actual policy changes are accepted here.
    """
    if not isinstance(trace, dict) or trace.get("result") != "sat" or trace.get("mutant") is not None:
        raise ValueError("use a satisfiable cumulative witness without injected faults")
    tool = trace.get("tool")
    if (candidate.name != reference.name or candidate.unit != reference.unit or not isinstance(tool, str)
            or tool not in candidate.rules or tool not in reference.rules):
        raise ValueError("incomparable policies or unknown tool")
    amounts, times, approved = trace.get("amounts"), trace.get("times"), trace.get("approved")
    if (type(amounts) is not list or type(times) is not list or type(approved) is not bool
            or not 1 <= len(amounts) == len(times) <= MAX_CALLS
            or any(type(n) is not int or not 1 <= n <= 10**15 for n in amounts)
            or any(type(t) is not int or not 0 <= t <= 10**15 for t in times)
            or times[0] != 0 or sorted(times) != times):
        raise ValueError("expected bounded positive amounts and ordered times starting at zero")
    bound = trace.get("max_calls")
    if type(bound) is not int or not len(amounts) <= bound <= MAX_CALLS:
        raise ValueError("invalid call bound")
    window, limit = trace.get("reference_window"), trace.get("reference_limit")
    if type(window) is not int or type(limit) is not int or (window, limit) not in _caps(reference, tool):
        raise ValueError("reference limit or window does not match the policy")
    reference_totals = _totals(amounts, times, window)
    candidate_totals = _totals(amounts, times, candidate.window)
    expected = {
        "calls": len(amounts), "candidate_window": candidate.window, "candidate_totals": candidate_totals,
        "reference_totals": reference_totals, "excess": reference_totals[-1] - limit,
    }
    # Compare canonical encodings to keep JSON booleans distinct from integers.
    if any(canonical(trace.get(k)) != canonical(v) for k, v in expected.items()):
        raise ValueError("the reported totals disagree with the replay")
    if any(name in trace and trace[name] != digest for name, digest in (
        ("policy_sha256", candidate.sha256), ("reference_sha256", reference.sha256),
    )):
        raise ValueError("policy digest mismatch")
    breach = expected["excess"] > 0 and replay_split(candidate, reference, tool, trace, approved=approved)
    return {
        **expected, "policy_sha256": candidate.sha256, "reference_sha256": reference.sha256, "tool": tool,
        "unit": candidate.unit, "amounts": amounts, "times": times, "approved": approved,
        "reference_limit": limit, "reference_window": window, "breach_reproduced": breach,
        "scope": "single account, eligible resources, immediate confirmation, cumulative limits only",
    }


def summary(report):
    from graft.simulation import amount

    def money(n):
        return amount(n, report["unit"])

    heading = "Concrete replay  |  eligible resources  |  approvals " + ("assumed" if report["approved"] else "absent")
    lines = [heading, f"Reference cap  {money(report['reference_limit'])}"]
    for i, (t, value, total) in enumerate(zip(
        report["times"], report["amounts"], report["reference_totals"], strict=True
    ), start=1):
        lines.append(f"Call {i}  +{t}s  {money(value):>10}  |  requested in window {money(total)}")
    if report["breach_reproduced"]:
        lines.append(f"BREACH REPRODUCED  |  excess {money(report['excess'])}")
    else:
        lines.append("NO BREACH REPRODUCED  |  this sequence only")
    return "\n".join(lines)
