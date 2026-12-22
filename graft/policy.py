"""Small closed policy language. All amounts are positive integers in the declared unit."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from types import MappingProxyType, SimpleNamespace

from graft.guard import canonical, digest
from graft.ledger import Budget, identifier, integer

UNITS = ("USD.cent", "EUR.cent", "count", "token", "USD.micro")
FORMAT = "graft-policy/1"


def strict_json(data):
    def pairs(fields):
        obj = {}
        for key, value in fields:
            if key in obj:
                raise ValueError("duplicate key")
            obj[key] = value
        return obj

    def reject(_):
        raise ValueError("only integer numbers are allowed")

    return json.loads(data, object_pairs_hook=pairs, parse_float=reject, parse_constant=reject)


POLICY_BYTES = 262_144


def read_policy(path):
    """Select a format by suffix. Bound input before parsing, including in the web and CLI paths."""
    with path.open("rb") as stream:
        return parse_policy(stream.read(POLICY_BYTES + 1), yaml_format=path.suffix.lower() in (".yaml", ".yml"))


def parse_policy(raw, *, yaml_format=False):
    """Decode JSON or the data-only YAML subset without implicit dates, object constructors or merges."""
    if isinstance(raw, str):
        raw = raw.encode()
    if not isinstance(raw, bytes) or len(raw) > POLICY_BYTES:
        raise ValueError("policy must fit in 256 KiB")
    try:
        text = raw.decode("utf-8")
        if not yaml_format:
            return strict_json(text)
        return _yaml(text)
    except RecursionError as exc:
        raise ValueError("policy nested too deeply") from exc


def _yaml(text):
    import yaml

    def convert(node, *, key=False):
        if isinstance(node, yaml.ScalarNode):
            value = node.value
            if key:
                if value == "<<":
                    raise ValueError("merge keys are forbidden")
                return value
            if node.style is None:
                if value in ("true", "false"):
                    return value == "true"
                if re.fullmatch(r"-?(0|[1-9][0-9]*)", value):
                    return int(value)
                if value in ("", "null", "~"):
                    return None
            return value
        if key:
            raise ValueError("scalar keys required")
        if isinstance(node, yaml.SequenceNode):
            return [convert(child) for child in node.value]
        if isinstance(node, yaml.MappingNode):
            result = {}
            for name, child in node.value:
                field = convert(name, key=True)
                if field in result:
                    raise ValueError("duplicate key")
                result[field] = convert(child)
            return result
        raise ValueError("unsupported YAML value")

    try:
        depth = 0
        for index, event in enumerate(yaml.parse(text, Loader=yaml.BaseLoader)):
            if getattr(event, "anchor", None) is not None or getattr(event, "tag", None) is not None:
                raise ValueError("YAML aliases, anchors and explicit tags are forbidden")
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
            if isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1
            if index >= 16384 or depth > 32:
                raise ValueError("YAML policy too complex")
        return convert(yaml.compose(text, Loader=yaml.BaseLoader))
    except yaml.YAMLError as exc:
        raise ValueError("invalid YAML policy") from exc


def _keys(data, required, optional=()):
    if type(data) is not dict or set(required) - data.keys() or data.keys() - set(required) - set(optional):
        if type(data) is not dict:
            raise ValueError("expected a map of fields")
        missing, unknown = sorted(set(required) - data.keys()), sorted(data.keys() - set(required) - set(optional))
        raise ValueError(". ".join(f"{label} {', '.join(names)}" for label, names in (
            ("missing", missing), ("unknown", unknown), ("optional", sorted(optional))) if names))


def _names(values):
    if not isinstance(values, list):
        raise ValueError("expected an array")
    names = tuple(sorted(identifier(value) for value in values))
    if len(set(names)) != len(names):
        raise ValueError("redundant entries")
    return names


@dataclass(frozen=True)
class Rule:
    role: str
    minimum: int
    maximum: int
    approval_above: int
    max_age: int | None
    facts: tuple
    requires: tuple
    prohibited: tuple
    fulfills: str | None
    review: bool
    postconditions: tuple
    cumulative_approval_above: int
    rolling_60: int | None
    lifetime: int | None
    taint_step_up: bool

    def acknowledges(self, facts):
        return type(facts) is dict and all(facts.get(k) is v for k, v in self.postconditions)

    def evaluate(self, *, amount, identity, record, now, fulfilled, used, minute_used=None, lifetime_used=None,
                 ifc_checked=False):
        integer(amount)
        integer(used, 0)
        if self.taint_step_up and ifc_checked is not True:
            return "verified_read_required"
        if self.rolling_60 is not None and (minute_used is None or integer(minute_used, 0) + amount > self.rolling_60):
            return "rolling_limit"
        if self.lifetime is not None and (lifetime_used is None or integer(lifetime_used, 0) + amount > self.lifetime):
            return "lifetime_limit"
        if identity.role != self.role:
            return "role_required"
        if not self.minimum <= amount <= self.maximum:
            return "amount_out_of_range"
        if self.review and not identity.approver:
            return "human_review"
        if (amount > self.approval_above or amount + used > self.cumulative_approval_above) and not identity.approver:
            return "approval_required"
        if identity.approver in (identity.human, identity.agent, identity.service):
            return "separation_of_duties"
        if record["state"] in self.prohibited:
            return "prohibited_transition"
        if record["created"] > now or (self.max_age is not None and now - record["created"] > self.max_age):
            return "outside_window"
        if any(record["facts"].get(k) is not v for k, v in self.facts):
            return "precondition_failed"
        if not set(self.requires).issubset(fulfilled):
            return "dependency_unverified"
        return ""


@dataclass(frozen=True)
class Policy:
    name: str
    version: int
    unit: str
    limit: int
    window: int
    rules: MappingProxyType
    sha256: str

    def budget(self, account):
        return Budget(digest([self.name, identifier(account)]), self.unit, self.limit, self.window)

    def explain(self):
        window = f"over the last {self.window} seconds" if self.window else "over the account lifetime"
        return [f"{self.name} v{self.version} allows {self.limit} {self.unit} per account {window}."] + [
            f"{name} requires {r.role}, {r.minimum}–{r.maximum} {self.unit}, "
            f"{'human review' if r.review else f'independent approval above {r.approval_above}'}. "
            f"Cumulative approval threshold {r.cumulative_approval_above}. "
            f"Required facts {dict(r.facts)}. Verified prerequisites {list(r.requires)}. "
            f"Blocked states {list(r.prohibited)}. Postconditions {dict(r.postconditions)}. "
            f"Obligation {r.fulfills or 'none'}."
            + ("" if r.fulfills else " A repeat under a new business key is limited only by the account caps.")
            + (f" 60-second account cap {r.rolling_60}." if r.rolling_60 else "")
            + (f" Lifetime account cap {r.lifetime}." if r.lifetime else "")
            + (" Require a verified receipt and post-taint approval." if r.taint_step_up else "")
            for name, r in self.rules.items()
        ]


def warnings(policy):
    """Valid choices that permit something an author may not expect."""
    return [
        f"{name} has no `fulfills` obligation, so a second call for the same resource under a new business key "
        "is limited only by the account caps" for name, rule in policy.rules.items() if not rule.fulfills
    ]


def _whole(name, value, minimum=1):
    try:
        return integer(value, minimum)
    except ValueError as exc:
        raise ValueError(f"invalid integer: {name} must be a whole number of at least {minimum}") from exc


def compile_policy(data):
    _keys(data, ("format", "id", "version", "unit", "limit", "window_seconds", "rules"))
    if data["format"] != FORMAT or data["unit"] not in UNITS:
        raise ValueError(f"unsupported format or unit, use {FORMAT} and one of {', '.join(UNITS)}")
    name = identifier(data["id"])
    version, limit = _whole("version", data["version"]), _whole("limit", data["limit"])
    window = _whole("window_seconds", data["window_seconds"], 0)
    if type(data["rules"]) is not dict or not 1 <= len(data["rules"]) <= 128:
        raise ValueError("expected 1–128 rules")
    rules = {}
    for name_key in data["rules"]:
        identifier(name_key)
    for tool, spec in sorted(data["rules"].items()):
        identifier(tool)
        _keys(
            spec,
            ("role", "maximum"),
            (
                "rolling_60",
                "lifetime",
                "taint_step_up",
                "minimum",
                "approval_above",
                "cumulative_approval_above",
                "max_age",
                "facts",
                "requires",
                "prohibited",
                "fulfills",
                "review",
                "postconditions",
            ),
        )
        low, high = _whole(f"minimum of {tool}", spec.get("minimum", 1)), _whole(f"maximum of {tool}", spec["maximum"])
        if low > high or high > limit:
            raise ValueError(f"contradictory or unreachable bounds for {tool}: minimum {low}, maximum {high}, "
                             f"limit {limit}")
        threshold = integer(spec.get("approval_above", high), 0)
        aggregate = integer(spec.get("cumulative_approval_above", limit), 0)
        if threshold > high or aggregate > limit:
            raise ValueError("unreachable approval threshold")
        facts, review = spec.get("facts", {}), spec.get("review", False)
        if type(facts) is not dict or any(type(v) is not bool for v in facts.values()) or type(review) is not bool:
            raise ValueError("boolean facts and review flag required")
        post = spec.get("postconditions", {})
        if type(post) is not dict or any(type(v) is not bool for v in post.values()):
            raise ValueError("expected boolean postconditions")
        if type(spec.get("taint_step_up", False)) is not bool:
            raise ValueError("taint_step_up must be boolean")
        required = _names(spec.get("requires", []))
        effect = identifier(spec["fulfills"]) if "fulfills" in spec else None
        if effect in required:
            raise ValueError("self-dependent obligation")
        rules[tool] = Rule(
            identifier(spec["role"]),
            low,
            high,
            threshold,
            integer(spec["max_age"], 0) if "max_age" in spec else None,
            tuple(sorted((identifier(k), v) for k, v in facts.items())),
            required,
            _names(spec.get("prohibited", [])),
            effect,
            review,
            tuple(sorted((identifier(k), v) for k, v in post.items())),
            aggregate,
            integer(spec["rolling_60"]) if "rolling_60" in spec else None,
            integer(spec["lifetime"]) if "lifetime" in spec else None,
            spec.get("taint_step_up", False),
        )
    # Resolve prerequisites produced in this policy. Dependencies supplied by a trusted
    # external reviewer are treated as initially available. Alternative producers are allowed.
    remaining = {rule.fulfills for rule in rules.values() if rule.fulfills}
    while remaining:
        ready = {rule.fulfills for rule in rules.values() if not remaining.intersection(rule.requires)}
        if not remaining.intersection(ready):
            raise ValueError("unresolvable obligation cycle")
        remaining.difference_update(ready)
    return Policy(name, version, data["unit"], limit, window, MappingProxyType(rules), digest(data))


def replay_decision(policy, tool, example):
    """Re-evaluate the concrete candidate using the runtime rule evaluator, independent of the formula."""
    _keys(example, ("amount", "used", "role", "state", "age", "facts", "approved", "fulfilled", "eligible", "provider"),
          ("minute_used", "lifetime_used", "untrusted", "step_up", "read_verified"))
    for name in ("untrusted", "step_up", "read_verified"):
        if name in example and type(example[name]) is not bool:
            raise ValueError("invalid simulated IFC status")
    for name in ("minute_used", "lifetime_used"):
        if name in example:
            integer(example[name], 0)
    if type(example["approved"]) is not bool:
        raise ValueError("approval must be boolean")
    for field in ("facts", "provider"):
        values = example[field]
        if type(values) is not dict or any(type(v) is not bool for v in values.values()):
            raise ValueError("boolean facts required")
    _names(example["fulfilled"])
    _names(example["eligible"])
    integer(example["age"], 0)
    identifier(example["state"])
    identifier(example["role"])
    if tool not in policy.rules:
        return "unknown_tool"
    rule = policy.rules[tool]
    who = SimpleNamespace(role=example["role"], human="human", agent="agent", service="service",
                          approver="reviewer" if example["approved"] else None)
    record = {"created": 0, "state": example["state"], "facts": example["facts"]}
    reason = rule.evaluate(amount=example["amount"], identity=who, record=record, now=example["age"],
                           fulfilled=example["fulfilled"], used=example["used"],
                           minute_used=example.get("minute_used"), lifetime_used=example.get("lifetime_used"),
                           ifc_checked=example.get("read_verified", False)
                           and (not example.get("untrusted", True) or example.get("step_up", False)))
    if reason:
        return reason
    if example["amount"] + example["used"] > policy.limit:
        return "cumulative_limit"
    if rule.fulfills and rule.fulfills not in example["eligible"]:
        return "entitlement_unavailable"
    if not rule.acknowledges(example["provider"]):
        return "postcondition_failed"
    return "confirmed"


def difference(before, after):
    """Report semantic changes separately from transport formatting and revision metadata."""
    from dataclasses import asdict

    if before.name != after.name:
        raise ValueError("policy identity changed")
    changes = {}
    for attr in ("unit", "limit", "window"):
        if getattr(before, attr) != getattr(after, attr):
            changes[attr] = [getattr(before, attr), getattr(after, attr)]
    for name in sorted(before.rules.keys() | after.rules.keys()):
        old, new = before.rules.get(name), after.rules.get(name)
        if old != new:
            changes["rules." + name] = [asdict(old) if old else None, asdict(new) if new else None]
    return {
        "changes": changes,
        "before_sha256": before.sha256,
        "after_sha256": after.sha256,
        "version_increased": after.version > before.version,
        "migration_required": bool({"unit", "limit", "window"} & changes.keys()),
    }


def migrate(data, patch):
    """Generate an offline candidate. Never rewrite a live budget or drop historical exposure."""
    policy = compile_policy(data)
    _keys(patch, (), ("limit", "window_seconds", "rules"))
    new = {**data, **patch, "version": policy.version + 1}
    return {"candidate": new, "diff": difference(policy, compile_policy(new))}


def counterexample(policy, tool, *, reference=None, mutant=None, solver="integer"):
    """Two calls on a fixed account with satisfied nonnumeric guards and integer time."""
    rule = policy.rules[tool]
    ref = reference or policy
    if policy.unit != ref.unit or policy.name != ref.name or tool not in ref.rules:
        raise ValueError("incomparable policies")
    if mutant not in (None, "per_call", "early_expiry", "race", "session_reset"):
        raise ValueError("unknown mutant")
    if any(r.rolling_60 or r.lifetime for r in (rule, ref.rules[tool])):
        if solver == "z3":
            from graft import smt

            return smt.split(policy, tool, reference=ref, max_calls=2, mutant=mutant)
        if solver != "integer":
            raise ValueError("unsupported solver")
        return _two_call_caps(policy, tool, ref, mutant)
    # Earliest second call where the candidate resets but the reference still holds.
    boundary = policy.window
    if mutant == "early_expiry" and boundary:
        boundary -= 1
    resets = mutant in ("per_call", "race", "session_reset") or (
        bool(policy.window) and (not ref.window or boundary < ref.window)
    )
    delay = boundary if resets and mutant in (None, "early_expiry") else 0
    low, high = rule.minimum, rule.maximum
    cap = 2 * high if resets else policy.limit
    target = max(2 * low, ref.limit + 1)
    if solver == "z3":
        import z3

        x, y = z3.Ints("first second")
        model = z3.Optimize()
        model.set(timeout=1500)
        model.add(low <= x, x <= high, low <= y, y <= high, x + y <= cap, x + y > ref.limit)
        model.minimize(x + y)
        model.minimize(x)
        result = model.check()
        if result == z3.unknown:
            return {"result": "unknown", "solver": solver}
        calls = [model.model()[v].as_long() for v in (x, y)] if result == z3.sat else []
    elif solver == "integer":
        first = max(low, target - high)
        calls = [first, target - first] if target <= min(2 * high, cap) else []
    else:
        raise ValueError("unsupported solver")
    return {
        "result": "sat" if calls else "unsat",
        "solver": solver,
        "tool": tool,
        "mutant": mutant,
        "scope": "two successful calls against the reference cumulative limit, other guards satisfied",
        "amounts": calls,
        "delay_seconds": delay,
        "reference_limit": ref.limit,
        "excess": max(0, sum(calls) - ref.limit),
    }


def _two_call_caps(policy, tool, ref, mutant):
    """Enumerate the only points at which exposure changes in the two-call integer fragment."""
    def caps(p):
        r = p.rules[tool]
        return [(w, c) for w, c in ((p.window, p.limit), (60, r.rolling_60), (0, r.lifetime)) if c is not None]

    rule = policy.rules[tool]
    limits = caps(policy)
    high = min(rule.maximum, *(c for w, c in limits))
    low = rule.minimum
    early = int(mutant == "early_expiry")
    choices = []
    for delay in {0, *(w - early for w, _ in limits if w)}:
        counted = [c for w, c in caps(ref) if not w or delay < w]
        if not counted:
            continue
        ceiling = min(counted)
        target = max(2 * low, ceiling + 1)
        available = 2 * high
        if mutant not in ("per_call", "race", "session_reset"):
            for window, cap in limits:
                if not window or delay < window - early:
                    available = min(available, cap)
        if target <= available:
            choices.append((target, delay, max(low, target - high), ceiling))
    total, delay, first, ceiling = min(choices) if choices else (0, 0, 0, ref.limit)
    return {
        "result": "sat" if choices else "unsat", "solver": "integer", "tool": tool, "mutant": mutant,
        "amounts": [first, total - first] if choices else [], "delay_seconds": delay,
        "reference_limit": ceiling, "excess": max(0, total - ceiling),
        "scope": "two successful calls against all reference account limits, other guards satisfied",
    }


def analyze(data, *, reference=None, solver="integer"):
    policy = compile_policy(data)
    ref = compile_policy(reference) if reference is not None else policy
    changes = difference(ref, policy)
    findings = []
    if reference is not None and changes["changes"] and not changes["version_increased"]:
        findings.append({"change": "unversioned_upgrade"})
    if reference is not None and (
        policy.limit > ref.limit or (policy.window and (not ref.window or policy.window < ref.window))
    ):
        findings.append({"change": "weaker_cumulative_limit"})
    for tool, rule in policy.rules.items():
        if tool not in ref.rules:
            findings.append({"tool": tool, "change": "new_permission"})
            continue
        old = ref.rules[tool]
        if (rule.role, rule.fulfills) != (old.role, old.fulfills):
            findings.append({"tool": tool, "change": "authority_or_obligation_changed"})
        if rule.maximum > old.maximum or rule.minimum < old.minimum:
            findings.append({"tool": tool, "change": "wider_bounds"})
        if rule.maximum < old.maximum or rule.minimum > old.minimum:
            findings.append({"tool": tool, "change": "possible_false_denial"})
        if (
            set(old.postconditions) - set(rule.postconditions)
            or set(old.facts) - set(rule.facts)
            or set(old.prohibited) - set(rule.prohibited)
            or set(old.requires) - set(rule.requires)
            or (old.review and not rule.review)
            or (old.taint_step_up and not rule.taint_step_up)
            or (old.rolling_60 is not None and (rule.rolling_60 is None or rule.rolling_60 > old.rolling_60))
            or (old.lifetime is not None and (rule.lifetime is None or rule.lifetime > old.lifetime))
            or rule.approval_above > old.approval_above
            or rule.cumulative_approval_above > old.cumulative_approval_above
            or (old.max_age is not None and (rule.max_age is None or rule.max_age > old.max_age))
        ):
            findings.append({"tool": tool, "change": "weakened_guard"})
    findings.extend({"tool": t, "change": "removed_permission"} for t in sorted(ref.rules.keys() - policy.rules.keys()))
    checks = [counterexample(policy, t, reference=ref, solver=solver) for t in policy.rules if t in ref.rules]
    return {
        "sha256": policy.sha256,
        "diff": changes,
        "findings": findings,
        "checks": checks,
        "explanation": policy.explain(),
        "canonical_bytes": len(canonical(data)),
    }
