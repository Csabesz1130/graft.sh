"""Declarative, tightening-only rule overlays for the durable Gateway."""

from __future__ import annotations

from copy import deepcopy

from graft.ledger import identifier, integer
from graft.policy import compile_policy

FORMAT = "graft-hardening/1"
BOUNDS = ("maximum", "rolling_60", "lifetime")


def validate(patch):
    if type(patch) is not dict or set(patch) != {"format", "rules"} or patch["format"] != FORMAT:
        raise ValueError("invalid hardening patch")
    rules = patch["rules"]
    if type(rules) is not dict or not 1 <= len(rules) <= 128:
        raise ValueError("expected rules for 1 to 128 tools")
    for tool, change in rules.items():
        identifier(tool)
        if type(change) is not dict or not change or change.keys() - {
            *BOUNDS, "prohibited", "facts", "requires", "taint_step_up",
        }:
            raise ValueError("unknown or empty precondition")
        for bound in BOUNDS:
            if bound in change:
                integer(change[bound])
        if "taint_step_up" in change and change["taint_step_up"] is not True:
            raise ValueError("a patch cannot remove taint enforcement")
        for field in ("requires", "prohibited"):
            if field in change:
                seq = change[field]
                if type(seq) is not list or not seq or len({identifier(v) for v in seq}) != len(seq):
                    raise ValueError("expected nonempty array of unique names")
        if "facts" in change:
            facts = change["facts"]
            if type(facts) is not dict or not facts or any(type(v) is not bool for v in facts.values()):
                raise ValueError("expected boolean facts")
            for key in facts:
                identifier(key)


def apply_patch(policy, patch):
    """Apply offline, fail on contradictory facts and validate the composite policy before return."""
    base = compile_policy(policy)
    validate(patch)
    result = deepcopy(policy)
    for tool, delta in patch["rules"].items():
        if tool not in base.rules:
            raise ValueError("unknown tool in patch")
        rule = result["rules"][tool]
        for name in BOUNDS:
            if name in delta:
                rule[name] = min(rule.get(name, delta[name]), delta[name])
        if "approval_above" in rule:
            rule["approval_above"] = min(rule["approval_above"], rule["maximum"])
        if delta.get("taint_step_up"):
            rule["taint_step_up"] = True
        for key in ("requires", "prohibited"):
            if key in delta:
                rule[key] = sorted(set(rule.get(key, [])) | set(delta[key]))
        for key, value in delta.get("facts", {}).items():
            if rule.setdefault("facts", {}).get(key, value) is not value:
                raise ValueError("patch contradicts existing fact")
            rule["facts"][key] = value
    result["version"] += 1
    compile_policy(result)
    return result


def allows(trace, patch):
    """Independent concrete interpretation for labelled data and negative controls."""
    validate(patch)
    rule = patch["rules"].get(trace.tool, {})
    step = trace.proposal
    return (
        step.amount <= rule.get("maximum", 10**15)
        and step.amount + trace.prior(60) <= rule.get("rolling_60", 10**15)
        and step.amount + trace.prior() <= rule.get("lifetime", 10**15)
        and step.state not in rule.get("prohibited", ())
        and all(step.facts.get(name) is value for name, value in rule.get("facts", {}).items())
        and all(step.obligations.get(name) is True for name in rule.get("requires", ()))
        and (not rule.get("taint_step_up") or not step.untrusted or step.approved)
    )
