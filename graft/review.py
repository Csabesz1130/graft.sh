"""Offline agreement with reviewed, de-identified snapshots. No external actions or raw row output."""

from __future__ import annotations

from graft.ledger import identifier, integer
from graft.policy import parse_policy, replay_decision

MAX_ROWS = 10000
MAX_FILE = 8 * 1024 * 1024
MAX_LINE = 64 * 1024


def _counts():
    return {"correct_allow": 0, "correct_deny": 0, "false_refusals": 0, "missed_violations": 0}


def _record(result, expected, allowed):
    if allowed:
        key = "correct_allow" if expected else "missed_violations"
    else:
        key = "false_refusals" if expected else "correct_deny"
    result[key] += 1
    return allowed != expected


def _row(raw, seen, policies):
    row = parse_policy(raw)
    if type(row) is not dict or set(row) != {"case", "tool", "expected", "snapshot"}:
        raise ValueError
    case, tool = identifier(row["case"]), identifier(row["tool"])
    if case in seen or row["expected"] not in ("allow", "deny"):
        raise ValueError
    seen.add(case)
    snapshot = row["snapshot"]
    integer(snapshot["amount"])
    integer(snapshot["used"], 0)
    if not any(tool in p.rules for p in policies):
        raise ValueError
    decisions = []
    for policy in policies:
        rule = policy.rules.get(tool)
        if rule is not None:
            if rule.rolling_60 is not None and "minute_used" not in snapshot:
                raise ValueError
            if rule.lifetime is not None and "lifetime_used" not in snapshot:
                raise ValueError
            if rule.taint_step_up and not {"read_verified", "untrusted", "step_up"} <= snapshot.keys():
                raise ValueError
        decisions.append(replay_decision(policy, tool, snapshot) == "confirmed")
    return row["expected"] == "allow", decisions


def compare(path, candidate, reference=None):
    """Score one policy or a pair on independent, already adjudicated inputs."""
    policies = [candidate]
    if reference is not None:
        if (reference.name, reference.unit, reference.window) != (candidate.name, candidate.unit, candidate.window):
            raise ValueError("review snapshots require the same policy, unit and exposure window")
        policies.append(reference)
    tally = [_counts() for _ in policies]
    seen, lines = set(), []
    total = changed = 0
    with path.open("rb") as stream:
        while raw := stream.readline(MAX_LINE + 1):
            total += len(raw)
            if len(raw) > MAX_LINE or total > MAX_FILE or len(seen) >= MAX_ROWS:
                raise ValueError("review sample exceeds 10,000 rows, 8 MiB or 64 KiB per row")
            line = len(seen) + 1
            try:
                expected, decisions = _row(raw, seen, policies)
            except (TypeError, KeyError, ValueError, RecursionError, OverflowError):
                raise ValueError(f"invalid or duplicate review snapshot at line {line}") from None
            if _record(tally[0], expected, decisions[0]) and len(lines) < 20:
                lines.append(line)
            if reference is not None:
                _record(tally[1], expected, decisions[1])
                changed += decisions[0] != decisions[1]
    if not seen:
        raise ValueError("empty review sample")
    result = {"rows": len(seen), "candidate": tally[0], "first_mismatch_lines": lines,
              "scope": "independent snapshots, no provider calls, no savings estimate"}
    if reference is not None:
        result.update(reference=tally[1], decisions_changed=changed)
    return result


def summary(result):
    yield f"Reviewed sample  |  {result['rows']} independent snapshots"
    for name in ("reference", "candidate"):
        if name in result:
            counts = result[name]
            yield (f"{name.title():<10}  missed violations {counts['missed_violations']}  |  "
                   f"false refusals {counts['false_refusals']}")
    if result["first_mismatch_lines"]:
        yield "Check sample lines  " + ", ".join(map(str, result["first_mismatch_lines"]))
