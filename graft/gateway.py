"""Authenticated transaction boundary. Only registered adapters may dispatch or reconcile."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path

from graft import obligations as lifecycle
from graft.guard import canonical, digest
from graft.identity import Authority, Authorization
from graft.ifc import Bound, required
from graft.ledger import Conflict, Ledger, identifier, integer
from graft.policy import strict_json

MODES = ("shadow", "enforce", "enforce+receipt", "replay", "simulate", "approval-required")
OFFLINE = ("simulate", "replay")


class UnknownOutcome(RuntimeError):
    """External I/O may have happened. Use the same transaction for provider lookup."""

    def __init__(self, tx):
        super().__init__("outcome unavailable, reconcile before retry")
        self.tx = tx


class _IsolatedLedger(Ledger):
    """Only disconnected copies can synthesize outcomes."""


@contextmanager
def disconnected(authority, policy, mode, *, upstream=None, ifc=None):
    """Clone a local SQLite snapshot. No provider, signing key, network database or original writes."""
    db = authority.ledger.db
    if mode not in OFFLINE or db.postgres:
        raise ValueError("offline mode requires a local SQLite snapshot")
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "snapshot.sqlite"
        source = db.sqlite_connection(read_only=True)
        try:
            target = sqlite3.connect(path)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        local = _IsolatedLedger(path, clock=authority.ledger.clock)
        copy = Authority(local, authority.audience, authority._keys, grants=authority._grants.values())
        yield Gateway(copy, policy, mode=mode, upstream=upstream, ifc=ifc)


def tool_call(message):
    """Normalize four closed shapes. Authentication metadata is never interpreted as business input."""
    if type(message) is not dict:
        raise ValueError("invalid tool call")
    if message.get("type") == "function" and not message.keys() - {"type", "id", "function"}:
        fn = message["function"]
        if type(fn) is not dict or set(fn) != {"name", "arguments"}:
            raise ValueError("invalid function")
        tool, args = fn["name"], strict_json(fn["arguments"])
    elif message.get("type") == "tool_use" and not message.keys() - {"type", "id", "name", "input"}:
        tool, args = message["name"], message["input"]
    elif (
        message.get("jsonrpc") == "2.0" and message.get("method") == "tools/call"
        and set(message) == {"jsonrpc", "method", "id", "params"}
    ):
        params = message["params"]
        if type(params) is not dict or params.keys() - {"name", "arguments", "_meta"}:
            raise ValueError("invalid MCP envelope")
        tool, args = params["name"], params["arguments"]
    elif set(message) == {"tool", "arguments"}:
        tool, args = message["tool"], message["arguments"]
    else:
        raise ValueError("unsupported operation")
    if type(args) is not dict or set(args) != {"resource", "amount", "unit"}:
        raise ValueError("expected resource, amount and unit")
    identifier(args["resource"])
    integer(args["amount"])
    identifier(args["unit"])
    return identifier(tool), args.copy()


def _upstream(upstream, ifc):
    if ifc is not None:
        if type(ifc) is not Bound or (upstream is not None and upstream != ifc.upstream):
            raise ValueError("unbound IFC context")
        return ifc.upstream
    if upstream is not None and not re.fullmatch("[a-f0-9]{64}", upstream):
        raise ValueError("invalid upstream commitment")
    return upstream


def intent(policy, key, message, *, mode="enforce", upstream=None, ifc=None):
    if mode not in MODES:
        raise ValueError("invalid mode")
    tool, args = tool_call(message)
    proposal = {
        "policy": policy.sha256, "key": identifier(key), "tool": tool, "arguments": args, "mode": mode,
        "upstream_read_receipt_sha256": _upstream(upstream, ifc),
    }
    if ifc is not None:
        proposal["ifc_context_sha256"] = ifc.commitment
    return proposal


def validate_ack(ack, tx, amount, postconditions=()):
    """Only a trusted adapter may supply provider responses. A timeout is never proof of non-execution."""
    if (
        type(ack) is dict and ack.get("transaction") == tx and type(ack.get("amount")) is int
        and ack["amount"] == amount and ack.get("outcome") in ("confirmed", "not_applied")
        and isinstance(ack.get("reference"), str) and ack["reference"].strip()
    ):
        if ack["outcome"] == "not_applied":
            return "FAILED" if ack.get("authoritative") is True else "UNKNOWN"
        facts = ack.get("facts", {})
        if type(facts) is dict and all(facts.get(k) is v for k, v in postconditions):
            return "CONFIRMED"
    return "UNKNOWN"


class Gateway:
    def __init__(self, authority, policy, provider=None, *, mode="enforce", upstream=None, ifc=None):
        if mode not in MODES:
            raise ValueError("invalid mode")
        if mode == "enforce+receipt" and not authority.ledger.signer:
            raise ValueError("missing signer")
        if mode in OFFLINE and (provider is not None or not isinstance(authority.ledger, _IsolatedLedger)):
            raise ValueError("use disconnected() for replay or simulation")
        if mode == "shadow" and provider is not None:
            raise ValueError("preview cannot have an upstream")
        self.auth, self.ledger, self.policy = authority, authority.ledger, policy
        self._mode, self.provider, self.upstream = mode, provider, _upstream(upstream, ifc)
        self._ifc = ifc
        if ifc is not None and mode not in (*OFFLINE, "shadow"):
            ifc.install(self.ledger, policy.sha256)

    @property
    def ifc(self):
        return self._ifc

    @property
    def mode(self):
        return self._mode

    def intent(self, key, message):
        return intent(self.policy, key, message, mode=self.mode, upstream=self.upstream, ifc=self.ifc)

    def _authenticate(self, request, scope, payload):
        return self.auth.authenticate(request, scope, payload, policy=self.policy)

    def _read(self, sql, tenant, resource):
        record = self.ledger.fact(sql, tenant, "resource", resource)
        if not record or record["owner"] != tenant or record["policy"] != self.policy.sha256:
            raise PermissionError("missing or stale policy state")
        return record

    def provision(self, request, resource, account, created, facts, obligations, state="open", *, entitlement_ids=None):
        payload = {
            "resource": resource,
            "account": account,
            "created": created,
            "facts": facts,
            "obligations": obligations,
            "state": state,
            "policy": self.policy.sha256,
        }
        if entitlement_ids is not None:
            payload["entitlement_ids"] = entitlement_ids
        payload = strict_json(canonical(payload))
        principal, consume = self._authenticate(request, "admin", payload)
        tenant = principal.tenant
        identifier(resource)
        principal.require_account(identifier(account))
        identifier(state)
        integer(created, 0)
        if state == "closed":
            raise Conflict("cannot provision a closed case")
        if not isinstance(payload["obligations"], dict):
            raise ValueError("invalid obligations")
        facts = payload["facts"]
        if not isinstance(facts, dict) or any(type(v) is not bool for v in facts.values()):
            raise ValueError("invalid facts")
        external_ids = payload.pop("entitlement_ids", {})
        with self.ledger.atomic(tenant) as (sql, now):
            consume(sql, now)
            if created > now or self.ledger.fact(sql, tenant, "resource", resource):
                raise Conflict("existing or future resource")
            due = payload["obligations"]
            emergency = self.policy.name == "klinova-clinical-admin" and facts.get("emergency") is True
            if emergency:
                # The signed triage flag creates an independent handoff even if disclosure
                # was not requested. No clinical text is sent or retained by this adapter.
                if due.get("disclosure", 0) != 0:
                    raise Conflict("emergency intake requires a handoff without disclosure")
                due = {**due, "emergency_handoff": 1, "disclosure": 0}
            if self.policy.name == "saas-stripe-billing":
                if "cash_refund" not in external_ids:
                    raise ValueError("the billing authority must bind the original invoice")
                if facts.get("cash_required") is True:
                    integer(due.get("cash_refund"))
            tasks = lifecycle.create(self.policy, due, external_ids, principal.human, now)
            if emergency:
                lifecycle.event(tasks["emergency_handoff"], "escalated", now, actor=principal.human)
            lifecycle.bind(self.ledger, sql, tenant, self.policy, account, resource, tasks, external_ids)
            self.ledger.put(
                sql, tenant, "resource", resource, {**payload, "owner": tenant, "obligations": tasks, "pending": []}
            )

    def assess(self, request, resource, obligation, amount, reason):
        payload = {"resource": resource, "obligation": obligation, "amount": amount,
                   "reason": reason, "policy": self.policy.sha256}
        principal, consume = self._authenticate(request, "admin", payload)
        tenant = principal.tenant
        with self.ledger.atomic(tenant) as (sql, now):
            consume(sql, now)
            record = self._read(sql, tenant, resource)
            principal.require_account(record["account"])
            lifecycle.assess(record, obligation, amount, principal.human, reason, now)
            self.ledger.put(sql, tenant, "resource", resource, record)

    def approve(self, request, proposal, requester, expires, *, executor_kid):
        identifier(requester)
        expected = self.intent(proposal["key"], {"tool": proposal["tool"], "arguments": proposal["arguments"]})
        if proposal != expected or proposal["tool"] not in self.policy.rules:
            raise PermissionError("wrong approval intent")
        payload = {"intent": expected, "requester": requester, "expires": expires, "executor_kid": executor_kid}
        principal, consume = self._authenticate(request, "approve", payload)
        grant = self.auth.grant(principal, self.policy)
        if principal.human == requester:
            raise PermissionError("self approval")
        with self.ledger.atomic(principal.tenant) as (sql, now):
            consume(sql, now)
            if not now < integer(expires) <= min(now + 3600, grant.expires, principal.expires):
                raise ValueError("approval expiry")
            record = self._read(sql, principal.tenant, expected["arguments"]["resource"])
            principal.require_account(record["account"])
            grantee = self.auth.grantee(executor_kid, principal.tenant, requester, expected["tool"], record["account"])
            if principal.human in (grantee.agent, grantee.service):
                raise PermissionError("approval must be independent")
            if record["pending"] or record["state"] == "closed":
                raise Conflict("unavailable resource")
            self.ledger.put(
                sql, principal.tenant, "approval", digest([expected, requester]),
                {"human": principal.human, "expires": expires, "kid": request.kid,
                 "subject": self.auth.subject(grantee),
                 "record_sha256": digest(record), "policy_sha256": self.policy.sha256},
            )

    def call(self, request, key, message):
        flow = self.ifc
        proposal = intent(self.policy, key, message, mode=self.mode, upstream=self.upstream, ifc=flow)
        tool, args = proposal["tool"], proposal["arguments"]
        principal, consume = self._authenticate(request, "execute/" + tool, proposal)
        tenant, resource, amount = principal.tenant, args["resource"], args["amount"]
        rule = self.policy.rules.get(tool)
        if rule is None or args["unit"] != self.policy.unit:
            raise PermissionError("unrecognized action or unit")
        with self.ledger.atomic(tenant) as (sql, _):
            account = self._read(sql, tenant, resource)["account"]
        principal.require_account(account)
        grant = self.auth.grant(principal, self.policy)
        budget = self.policy.budget(account)
        context = {
            "mode": self.mode,
            "authority": grant.authority,
            "human": principal.human,
            "agent": principal.agent,
            "service": principal.service,
            "policy_sha256": self.policy.sha256,
            "policy_version": self.policy.version,
            "resource": resource,
            "tool": tool,
            "effect": rule.fulfills,
            "upstream_read_receipt_sha256": proposal["upstream_read_receipt_sha256"],
            "signed": self.mode == "enforce+receipt",
        }
        if flow is not None:
            context["ifc_context_sha256"] = proposal["ifc_context_sha256"]
        snapshot = {}

        def check(sql, now, used):
            if flow is not None:
                why = flow.check(
                    self.ledger, sql, now, tenant=tenant, human=principal.human, key=key, tool=tool,
                    arguments=args, policy_sha256=self.policy.sha256, consume=self.mode not in ("shadow", "replay"),
                    require_step_up=rule.taint_step_up,
                )
                if why:
                    return why
            elif required(self.ledger, sql, tenant, self.policy.sha256):
                return "DENIED_MISSING_READ_RECEIPT"
            record = self._read(sql, tenant, resource)
            if record["account"] != account or record["state"] == "closed":
                return "resource_unavailable"
            if record["pending"]:
                return "reconciliation_required"
            if self.policy.name == "klinova-clinical-admin" and record["facts"].get("emergency") is not False:
                return "human_escalation_required"
            if principal.role != rule.role:
                return "role_required"
            tasks = record["obligations"]
            if rule.fulfills and not lifecycle.available(tasks, rule.fulfills, amount):
                return "entitlement_unavailable"
            if used + amount > budget.ceiling:
                return "cumulative_limit"
            approval = self.ledger.fact(sql, tenant, "approval", digest([proposal, principal.human]))
            approver = self.auth.current_approver(sql, now, principal, grant, approval, account, digest(record))
            if self.mode == "approval-required" and not approver:
                return "approval_required"
            who = Authorization(
                principal.human,
                principal.agent,
                principal.service,
                principal.role,
                self.policy.sha256,
                tenant,
                approver,
            )
            fulfilled = [name for name, t in tasks.items() if t["state"] == "verified"]
            # All three views include live holds regardless of age. Read them under the reservation lock.
            extra = {}
            for field, seconds, cap in (("minute_used", 60, rule.rolling_60), ("lifetime_used", 0, rule.lifetime)):
                if cap is not None:
                    extra[field] = used if budget.seconds == seconds else self.ledger._used(
                        sql, tenant, replace(budget, seconds=seconds), now
                    )
            why = rule.evaluate(amount=amount, identity=who, record=record, now=now, fulfilled=fulfilled, used=used,
                                ifc_checked=flow is not None, **extra)
            if why:
                return why
            state = record if flow is None else {"resource": record, "ifc": proposal["ifc_context_sha256"]}
            if extra:
                state = {"snapshot": state, "exposure": extra}
            snapshot.update(record_sha256=digest(state), approver=approver, decision_time=now)
            return ""

        def claim(sql, tx):
            record = self._read(sql, tenant, resource)
            lifecycle.claim(record, rule.fulfills, amount, tx, snapshot["decision_time"], principal.human)
            self.ledger.put(sql, tenant, "resource", resource, record)

        if self.mode in ("replay", "shadow"):
            with self.ledger.atomic(tenant) as (sql, now):
                consume(sql, now)
                used = self.ledger._used(sql, tenant, budget, now)
                why = check(sql, now, used) or ("cumulative_limit" if used + amount > budget.ceiling else "")
                if self.mode == "shadow":
                    self._observe(sql, tenant, budget, amount, why)
                return {"status": "WOULD_DENY" if why else "WOULD_ALLOW", "reason": why, "dispatched": False}
        if self.provider is None and self.mode != "simulate":
            raise ValueError("provider unavailable")
        decision = self.ledger.reserve(
            tenant,
            key,
            budget,
            amount,
            args,
            context=context,
            validate=check,
            authenticate=consume,
            dispatch=True,
            on_reserved=claim,
            snapshot=snapshot.copy,
        )
        if decision.replay or decision.status != "DISPATCHED":
            if self.mode == "simulate" and decision.status == "CONFIRMED":
                return {**asdict(decision), "status": "SIMULATED", "dispatched": False}
            return asdict(decision)
        try:
            if self.mode == "simulate":
                reply = {"transaction": decision.tx, "amount": amount, "outcome": "confirmed",
                         "reference": "sim", "facts": dict(rule.postconditions)}
            else:
                reply = self.provider(tenant, decision.tx, tool, args.copy())
            state = validate_ack(reply, decision.tx, amount, rule.postconditions)
        except Exception:
            state, reply = "UNKNOWN", None
        try:
            result = asdict(self._settle(tenant, decision.tx, decision.version, state, reply))
        except Exception as exc:
            raise UnknownOutcome(decision.tx) from exc
        if self.mode == "simulate":
            result.update(status="SIMULATED", dispatched=False)
        return result

    def _observe(self, sql, tenant, budget, amount, reason):
        key = digest([self.policy.sha256, budget.unit])
        empty = {"attempts": 0, "denied": 0, "exposure": 0, "reasons": {}}
        stats = self.ledger.fact(sql, tenant, "shadow", key, empty)
        stats["attempts"] += 1
        if reason:
            stats["denied"] += 1
            stats["exposure"] += amount
            stats["reasons"][reason] = stats["reasons"].get(reason, 0) + 1
        self.ledger.put(sql, tenant, "shadow", key, stats)

    def _settle(self, tenant, tx, version, status, reply):
        def finish(sql, now, context):
            record = self._read(sql, tenant, context["resource"])
            lifecycle.outcome(record, context["effect"], tx, status, now, reply)
            self.ledger.put(sql, tenant, "resource", context["resource"], record)

        if status == "UNKNOWN":
            return self.ledger.uncertain(tenant, tx, expected=version, on_change=finish)
        return self.ledger.transition(
            tenant, tx, status, expected=version, proof=reply, on_change=finish
        )

    def reconcile(self, request, tx, lookup):
        """Caller is the service operator. lookup is a trusted integration, never a tool argument."""
        if self.mode in (*OFFLINE, "shadow"):
            raise PermissionError("disconnected mode")
        principal, consume = self._authenticate(request, "reconcile", {"tx": tx})
        tenant = principal.tenant
        with self.ledger.atomic(tenant) as (sql, now):
            consume(sql, now)
            row = self.ledger._get(sql, tenant, tx)
            if (
                row["status"] not in ("DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED")
                or json.loads(row["context"])["policy_sha256"] != self.policy.sha256
            ):
                raise Conflict("not reconcilable")
            record = self._read(sql, tenant, json.loads(row["context"])["resource"])
            principal.require_account(record["account"])
        try:
            reply = lookup(tenant, tx)
        except Exception:
            reply = None
        rule = self.policy.rules[json.loads(row["context"])["tool"]]
        state = validate_ack(reply, tx, row["amount"], rule.postconditions)
        if state == "UNKNOWN":
            if row["status"] == "DISPATCHED":
                self._settle(tenant, tx, row["version"], "UNKNOWN", None)
            raise Conflict("no authoritative result")
        return asdict(self._settle(tenant, tx, row["version"], state, reply))

    def review(self, request, resource, action="inspect", obligation=None, reason=""):
        payload = {"resource": resource, "action": action, "obligation": obligation, "reason": reason}
        principal, consume = self._authenticate(request, "audit" if action == "inspect" else "review", payload)
        tenant = principal.tenant
        with self.ledger.atomic(tenant) as (sql, now):
            consume(sql, now)
            record = self._read(sql, tenant, resource)
            principal.require_account(record["account"])
            if (action == "attest" and obligation == "prediction_commitment"
                    and self.policy.name == "targetgraph-steiner-research"):
                if type(reason) is not str or not re.fullmatch("[0-9a-f]{64}", reason):
                    raise ValueError("expected the SHA-256 of registered predictions")
                # The reviewer signs the commitment. Do not let a second export or a policy
                # version change replace it once any resource in this study has been opened.
                study = record["account"]
                pinned = self.ledger.fact(sql, tenant, "registered_predictions", study)
                if pinned is not None and pinned != reason:
                    raise Conflict("study predictions already committed")
                self.ledger.put(sql, tenant, "registered_predictions", study, reason)
            result = lifecycle.review(
                self.ledger, sql, tenant, record, obligation, action, principal.human, reason, now
            )
            if action != "inspect" and result["status"] != "BLOCKED":
                self.ledger.put(sql, tenant, "resource", resource, record)
            return result
