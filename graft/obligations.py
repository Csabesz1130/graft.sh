"""Business-case lifecycle. Only the gateway can bind an execution to a claim."""

from __future__ import annotations

from graft.guard import digest
from graft.ledger import Conflict, identifier, integer

REVIEW_EDGES = {
    "eligible": {"offered", "deferred", "escalated", "unresolved"},
    "offered": {"deferred", "escalated", "unresolved"},
    "executed": {"verified"},
    "ineligible": {"waived"},
    "deferred": {"eligible", "escalated"},
    "escalated": {"eligible"},
    "unresolved": {"eligible", "escalated"},
}
COMPLETE = ("verified", "waived")
CLAIMABLE = ("eligible", "offered")


def event(task, state, now, *, actor=None, evidence=None):
    """Audit the transition without storing a human note or provider payload."""
    history = task.setdefault("history", [])
    history.append({
        "from": task.get("state"), "to": state, "time": now, "tx": task.get("tx"),
        "actor_sha256": digest(actor) if actor is not None else None, "evidence_sha256": evidence,
        "previous": digest(history[-1]) if history else None,
    })
    task["state"] = state


def reason_hash(reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2048:
        raise ValueError("review requires a bounded nonempty reason")
    return digest(reason)


def create(policy, supplied, external_ids, actor, now):
    if type(supplied) is not dict or type(external_ids) is not dict:
        raise ValueError("expected obligation and entitlement maps")
    managed = {rule.fulfills for rule in policy.rules.values() if rule.fulfills}
    names = managed.copy()
    names.update(name for rule in policy.rules.values() for name in rule.requires)
    names.update(identifier(name) for name in supplied)
    if external_ids.keys() - names or len(names) > 256:
        raise ValueError("unknown or excessive obligations")
    tasks = {}
    for name in sorted(names):
        amount = integer(supplied[name], 0) if name in supplied else None
        state = "unassessed" if amount is None else "eligible" if amount else "ineligible"
        task = {"amount": amount, "assessor_sha256": digest(actor), "external": name not in managed}
        event(task, state, now, actor=actor, evidence=digest([name, amount]))
        tasks[name] = task
    return tasks


def bind(ledger, sql, tenant, policy, account, resource, tasks, external_ids):
    for name, task in tasks.items():
        # Use the system-of-record line ID where several tickets can refer to the same entitlement.
        external = identifier(external_ids[name]) if name in external_ids else resource
        identity = digest([policy.name, account, name, external])
        if ledger.fact(sql, tenant, "entitlement", identity):
            raise Conflict("entitlement already provisioned")
        task["entitlement_sha256"] = identity
        ledger.put(sql, tenant, "entitlement", identity, digest(resource))


def assess(record, name, amount, actor, reason, now):
    task = record["obligations"].get(identifier(name))
    if not task or record["state"] == "closed" or record["pending"] or task["state"] != "unassessed":
        raise Conflict("assessment unavailable")
    task["amount"] = integer(amount, 0)
    task["assessor_sha256"] = digest(actor)
    event(task, "eligible" if amount else "ineligible", now, actor=actor, evidence=reason_hash(reason))


def unresolved(tasks):
    return sorted(name for name, task in tasks.items() if task["state"] not in COMPLETE)


def available(tasks, name, amount):
    task = tasks.get(name)
    return bool(task and task["state"] in CLAIMABLE and task["amount"] == amount and not task.get("tx"))


def claim(record, effect, amount, tx, now, human):
    if record["pending"]:
        raise Conflict("case has a pending action")
    if effect:
        if not available(record["obligations"], effect, amount):
            raise Conflict("entitlement already claimed")
        task = record["obligations"][effect]
        task["tx"] = tx
        task["claimant_sha256"] = digest(human)
        event(task, "claimed", now, actor=human)
    record["pending"].append(tx)


def outcome(record, effect, tx, status, now, proof):
    if tx not in record["pending"] or status not in ("UNKNOWN", "CONFIRMED", "FAILED"):
        raise Conflict("unmatched outcome")
    if effect:
        task = record["obligations"][effect]
        if task.get("tx") != tx or task["state"] not in ("claimed", "uncertain"):
            raise Conflict("entitlement changed")
        if status == "UNKNOWN":
            event(task, "uncertain", now)
        elif status == "CONFIRMED":
            task["proof_sha256"] = digest(proof)
            event(task, "executed", now, evidence=task["proof_sha256"])
        else:
            event(task, "eligible", now, evidence=digest(proof))
            del task["tx"]
            del task["claimant_sha256"]
    if status != "UNKNOWN":
        record["pending"].remove(tx)


def review(ledger, sql, tenant, record, name, action, actor, reason, now):
    tasks = record["obligations"]
    outstanding = unresolved(tasks)
    if action == "inspect":
        statuses = {tx: ledger._get(sql, tenant, tx)["status"] for tx in record["pending"]}
        return {"record": record, "unresolved": outstanding, "pending_states": statuses}
    if record["state"] == "closed":
        raise Conflict("closed cases are immutable")
    if action == "close":
        if record["pending"] or outstanding:
            return {"status": "BLOCKED", "unresolved": outstanding, "pending": len(record["pending"])}
        if not tasks and not reason.strip():
            return {"status": "BLOCKED", "reason": "positive_review_required", "unresolved": [], "pending": 0}
        record.update(state="closed", closure={
            "actor_sha256": digest(actor), "timestamp": now, "obligations_sha256": digest(tasks),
            "reason_sha256": reason_hash(reason) if reason else None,
        })
        return {"status": "closed"}

    task = tasks.get(identifier(name))
    if action == "attest" and task and task["external"] and (
        task["state"] == "eligible" or (name == "emergency_handoff" and task["state"] == "escalated")
    ):
        if task["assessor_sha256"] == digest(actor):
            raise PermissionError("independent external attestation required")
        event(task, "verified", now, actor=actor, evidence=reason_hash(reason))
        return {"status": "verified"}
    if (
        not task or action not in REVIEW_EDGES.get(task["state"], ())
        or task.get("tx") in record["pending"]
    ):
        raise Conflict("invalid review transition")
    if action == "verified":
        row = ledger._get(sql, tenant, task["tx"])
        if row["status"] != "CONFIRMED" or not row["proof"] or row["proof"] != task["proof_sha256"]:
            raise Conflict("verified requires confirmed provider evidence")
        if task["claimant_sha256"] == digest(actor):
            raise PermissionError("independent execution review required")
    if action == "waived" and (task["amount"] != 0 or task["assessor_sha256"] == digest(actor)):
        raise PermissionError("independent ineligibility review required")
    event(task, action, now, actor=actor, evidence=reason_hash(reason))
    return {"status": action}
