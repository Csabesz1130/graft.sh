"""One durable authorization before any credential can leave the wallet."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, replace
from types import MappingProxyType

from graft import ifc as flow
from graft import signing
from graft.gateway import UnknownOutcome, validate_ack
from graft.guard import digest
from graft.ifc.receipt import pinned as check_public
from graft.ledger import HELD, IN_FLIGHT_SECONDS, Budget, Conflict, Decision, identifier, integer

from .model import Limits, Mandate, Quote, Subject

# Only the stable graph and grouping keys live here. Amounts, times and finality
# always come from graft_tx, including after operator recovery or a process crash.
SCHEMA = """
CREATE TABLE IF NOT EXISTS graft_payment (
 tenant TEXT NOT NULL, tx TEXT NOT NULL, task TEXT NOT NULL, product TEXT NOT NULL,
 payer TEXT NOT NULL, payee TEXT NOT NULL, challenge TEXT,
 PRIMARY KEY (tenant,tx), UNIQUE (tenant,challenge),
 FOREIGN KEY (tenant,tx) REFERENCES graft_tx (tenant,tx)
);
CREATE INDEX IF NOT EXISTS graft_pay_task ON graft_payment(tenant,task);
CREATE INDEX IF NOT EXISTS graft_pay_product ON graft_payment(tenant,product);
CREATE INDEX IF NOT EXISTS graft_pay_payer ON graft_payment(tenant,payer)
"""
JOIN = " FROM graft_payment p JOIN graft_tx t ON p.tenant=t.tenant AND p.tx=t.tx "
PENDING = "t.status IN ('RESERVED','DISPATCHED','UNKNOWN','RECONCILIATION_REQUIRED')"
_LOCAL = threading.local()


def _budget(used, task_used, amount, limits):
    """Check the same locked snapshot in exact arithmetic and quantifier-free linear integer arithmetic."""
    reason = ""
    if used + amount > limits.per_minute:
        reason = "minute_budget"
    elif task_used + amount > limits.per_task:
        reason = "task_budget"
    if not limits.z3:
        return reason

    import z3

    # A default Z3 context must never be shared between concurrent gateway workers.
    if not hasattr(_LOCAL, "context"):
        _LOCAL.context = z3.Context()
    context = _LOCAL.context
    # SolverFor builds the logic symbol in the global context in some Z3Py releases.
    solver = z3.Solver(ctx=context)
    solver.set(timeout=1000)
    charge, minute, task = z3.Ints("charge minute task", ctx=context)
    solver.add(charge == amount, charge > 0, minute == used + charge, task == task_used + charge)
    solver.add(minute <= limits.per_minute, task <= limits.per_task)
    if solver.check() != (z3.unsat if reason else z3.sat):
        return "budget_proof_failed"
    return reason


def _cycle(sql, tenant, payer, payee, cutoff):
    """The proposed edge closes a cycle iff its recipient already reaches its sender."""
    return sql.one(
        "WITH RECURSIVE reach(node) AS (SELECT CAST(? AS TEXT) UNION SELECT p.payee"
        + JOIN + "JOIN reach r ON r.node=p.payer WHERE p.tenant=? AND ("
        + PENDING + " OR (t.status='CONFIRMED' AND t.updated>?))) SELECT 1 FROM reach WHERE node=? LIMIT 1",
        payee, tenant, cutoff, payer,
    ) is not None


def _price(ledger, sql, tenant, endpoint):
    return ledger.fact(sql, tenant, "payguard_price", endpoint)


def _observe(ledger, sql, tenant, endpoint, amount):
    price = _price(ledger, sql, tenant, endpoint)
    # A sequence of smaller increases may not ratchet the baseline upward.
    if price is None or amount < price:
        ledger.put(sql, tenant, "payguard_price", endpoint, amount)


class _DuplicateReference(Conflict):
    pass


class PayGuard:
    """Trusted service API. Subjects, limits, key pins and settlement adapters belong to the operator."""

    def __init__(self, ledger, tenant, user_keys, limits, *, ifc=None):
        self.ledger, self.tenant = ledger, identifier(tenant)
        self.user_keys = MappingProxyType(dict(user_keys))
        if not self.user_keys or not isinstance(limits, Limits):
            raise ValueError("payment policy and trusted user keys required")
        for human, public in self.user_keys.items():
            identifier(human)
            check_public(public)
        if len(set(self.user_keys.values())) != len(self.user_keys):
            raise ValueError("one payment signing key per user required")
        if ifc is not None and not isinstance(ifc, flow.Bound):
            raise TypeError("expected a bound read receipt")
        if ifc is not None and (ifc.gate.tenant != tenant or ifc.gate.human not in self.user_keys):
            raise Conflict("unregistered payment read subject")
        self.ifc, self.limits = ifc, limits
        self.signed = ledger.signer is not None
        self.policy_sha256 = digest(["payguard/1", asdict(limits), self.signed])
        self.budget = Budget("payguard:minute", limits.currency + ".micro", limits.per_minute, 60)
        with ledger.atomic(tenant) as (sql, _):
            if sql.postgres:
                sql.run("SELECT pg_advisory_xact_lock(777343163)")
            for statement in SCHEMA.split(";"):
                sql.run(statement)
            active = ledger.fact(sql, tenant, "payguard", "policy")
            if active is not None and active != self.policy_sha256:
                raise Conflict("payment policy changed without migration")
            if active is None:
                ledger.put(sql, tenant, "payguard", "policy", self.policy_sha256)
            for human, public in self.user_keys.items():
                pinned = ledger.fact(sql, tenant, "payguard_user", human)
                owner = ledger.fact(sql, tenant, "payguard_key", public.hex())
                if (pinned is not None and pinned != public.hex()) or (owner is not None and owner != human):
                    raise Conflict("payment key changed without rotation")
                if self.signed and public in (ledger.signer.public, ledger.signer.execution_public):
                    raise Conflict("separate user and receipt keys required")
                if pinned is None:
                    ledger.put(sql, tenant, "payguard_user", human, public.hex())
                    ledger.put(sql, tenant, "payguard_key", public.hex(), human)
            if self.ifc is not None:
                # The read requirement becomes visible in the same commit as the payment policy.
                self.ifc.gate.pin(ledger, sql, self.policy_sha256, persist=True)

    def observe(self, quote):
        """Operator-only price history seeding. It can only lower the baseline."""
        self._check_price(quote)
        with self.ledger.atomic(self.tenant) as (sql, _):
            _observe(self.ledger, sql, self.tenant, quote.endpoint, quote.amount)

    def set_price_baseline(self, quote):
        """Operator-only replacement, up or down, for example after a genuine price increase. Returns the old value."""
        self._check_price(quote)
        with self.ledger.atomic(self.tenant) as (sql, now):
            old = _price(self.ledger, sql, self.tenant, quote.endpoint)
            self.ledger.put(sql, self.tenant, "payguard_price", quote.endpoint, quote.amount)
            # There is no transaction, so the event carries the endpoint digest in its place.
            self.ledger._event(
                sql, self.tenant, now, quote.endpoint, "PRICE_BASELINE", f"from={old} to={quote.amount}",
            )
        return old

    def _check_price(self, quote):
        if not isinstance(quote, Quote) or quote.currency != self.limits.currency:
            raise ValueError("unexpected quote or currency")

    def _flow(self, sql, now, subject, product, arguments, *, probe=False):
        if self.ifc is None:
            if flow.required(self.ledger, sql, self.tenant, self.policy_sha256):
                return "DENIED_MISSING_READ_RECEIPT"
            return ""
        # Persist the read head even for rejected probes. Omit a step-up for a priced charge
        # so a preliminary tool call can neither use nor consume it.
        bound = replace(self.ifc, step_up=None) if probe else self.ifc
        return bound.check(
            self.ledger, sql, now, tenant=self.tenant, human=subject.human, key=subject.purchase, tool="pay",
            arguments=arguments, policy_sha256=self.policy_sha256, destination_domain=product.merchant,
        )

    def _active(self, sql, human, public):
        return (
            self.ledger.fact(sql, self.tenant, "payguard", "policy") == self.policy_sha256
            and self.ledger.fact(sql, self.tenant, "payguard_user", human) == public.hex()
        )

    def _probe(self, subject, route, envelope):
        """Prevent unauthorized probes. Replay a known decision without contacting the merchant again."""
        try:
            public = self.user_keys[subject.human]
            mandate = Mandate.verify(envelope, public)
        except (KeyError, PermissionError):
            return Decision("", "DENIED", "invalid_mandate", 0)
        with self.ledger.atomic(self.tenant) as (sql, now):
            if not self._active(sql, subject.human, public):
                return Decision("", "DENIED", "inactive_payment_authority", 0)
            if route.currency != self.limits.currency:
                return Decision("", "DENIED", "unsupported_currency", 0)
            why = mandate.check_scope(self.tenant, subject, route, now) or self._flow(
                sql, now, subject, route, {"probe": route.url}, probe=True,
            )
            if why:
                return Decision("", "DENIED", why, 0)
            row = sql.one(
                "SELECT * FROM graft_tx WHERE tenant=? AND idem=?",
                self.tenant, digest(["payguard/1", subject.purchase]),
            )
            if row is None:
                return None
            context = json.loads(row["context"])
            if (
                row["bucket"] != self.budget.bucket or context.get("human") != subject.human
                or context.get("task") != digest(subject.task) or context.get("route_sha256") != route.commitment
                or context.get("mandate_sha256") != digest(mandate.body())
                or context.get("ifc_sha256") != (self.ifc.commitment if self.ifc is not None else None)
            ):
                return Decision("", "DENIED", "purchase_changed", 0, True)
            return Decision(row["tx"], row["status"], row["reason"], row["version"], True)

    def _dispatch(self, subject, quote, envelope, *, route_sha256=None):
        if type(subject) is not Subject or type(quote) is not Quote:
            raise TypeError("trusted subject and normalized quote required")
        ledger, tenant = self.ledger, self.tenant
        try:
            public = self.user_keys[subject.human]
            mandate = Mandate.verify(envelope, public)
        except (KeyError, PermissionError):
            return Decision("", "DENIED", "invalid_mandate", 0), None

        # The business key excludes caller nonces, agent, challenge ID and network retry IDs.
        key = digest(["payguard/1", subject.purchase])
        args = asdict(quote)
        task = digest(subject.task)
        product = digest([subject.human, quote.merchant, quote.sku])
        challenge = digest([quote.merchant, quote.protocol, quote.challenge]) if quote.challenge else None
        context = {
            "signed": self.signed, "tool": "pay", "mode": "payguard", "authority": signing.key_id(public),
            "human": subject.human, "agent": subject.agent, "service": "payguard",
            "approver": subject.human if self.ifc is not None and self.ifc.step_up is not None else None,
            "policy_sha256": self.policy_sha256, "policy_version": 1, "task": task,
            "mandate_sha256": digest(mandate.body()), "protocol": quote.protocol, "merchant": quote.merchant,
            "route_sha256": route_sha256,
            "upstream_read_receipt_sha256": self.ifc.upstream if self.ifc is not None else None,
            "ifc_sha256": self.ifc.commitment if self.ifc is not None else None,
        }
        snapshot = {}

        def check(sql, now, used):
            if not self._active(sql, subject.human, public):
                return "inactive_payment_authority"
            why = mandate.check(tenant, subject, quote, now)
            if why:
                return why
            if quote.currency != self.limits.currency:
                return "unsupported_currency"
            if quote.expires is not None and now >= quote.expires:
                return "expired_challenge"
            why = self._flow(sql, now, subject, quote, args)
            if why:
                return why
            if challenge and sql.one(
                "SELECT 1 FROM graft_payment WHERE tenant=? AND challenge=?", tenant, challenge,
            ):
                return "spent_challenge"
            if sql.one(
                "SELECT 1" + JOIN + "WHERE p.tenant=? AND p.product=? AND " + PENDING + " LIMIT 1",
                tenant, product,
            ):
                return "reconciliation_required"
            baseline = _price(ledger, sql, tenant, quote.endpoint)
            if baseline is not None and quote.amount > self.limits.price_factor * baseline:
                return "price_spike"
            task_used = int(sql.one(
                "SELECT COALESCE(SUM(t.amount),0) AS total" + JOIN
                + "WHERE p.tenant=? AND p.task=? AND (" + PENDING + " OR t.status='CONFIRMED')", tenant, task,
            )["total"])
            why = _budget(used, task_used, quote.amount, self.limits)
            if why:
                return why
            if _cycle(sql, tenant, subject.agent, quote.payee, now - self.limits.cycle_seconds):
                return "counterparty_cycle"
            snapshot["record_sha256"] = digest([
                key, task, task_used, baseline, context["mandate_sha256"], context["ifc_sha256"], now,
            ])
            snapshot["authorized_at"] = now
            # Settlement, possibly by an operator much later, needs the endpoint to record the price paid.
            snapshot["endpoint"] = quote.endpoint
            return ""

        def claim(sql, tx):
            sql.run(
                "INSERT INTO graft_payment VALUES (?,?,?,?,?,?,?)",
                tenant, tx, task, product, subject.agent, quote.payee, challenge,
            )

        try:
            decision = ledger.reserve(
                tenant, key, self.budget, quote.amount, args, context=context, validate=check, on_reserved=claim,
                snapshot=snapshot.copy, dispatch=True,
            )
        except Conflict:
            # Even a fresh challenge or a changed amount cannot reopen an ambiguous purchase.
            with ledger.atomic(tenant) as (sql, _):
                row = sql.one("SELECT * FROM graft_tx WHERE tenant=? AND idem=?", tenant, key)
                if not row or row["bucket"] != self.budget.bucket:
                    raise
                if row["status"] in HELD and json.loads(row["context"])["human"] == subject.human:
                    return Decision(row["tx"], row["status"], "reconciliation_required", row["version"], True), None
                return Decision("", "DENIED", "purchase_changed", 0, True), None
        if decision.status != "DISPATCHED" or decision.replay:
            return decision, None
        return decision, (snapshot["authorized_at"], min(mandate.expires, quote.expires or mandate.expires))

    def _settle(self, decision, amount, ack):
        """Malformed/absent proof, non-authoritative failure and duplicate references all retain exposure."""
        state = validate_ack(ack, decision.tx, amount)
        if state != "UNKNOWN":
            try:
                reference = identifier(ack["reference"])

                def record(sql, _now, context):
                    scope = context["merchant"] if context["protocol"] == "acp" else context["protocol"]
                    key = digest([scope, reference])
                    if self.ledger.fact(sql, self.tenant, "payguard_reference", key):
                        raise _DuplicateReference
                    self.ledger.put(sql, self.tenant, "payguard_reference", key, decision.tx)
                    # Only a price that was paid is history. Rows from older versions recorded it at dispatch.
                    if state == "CONFIRMED" and "endpoint" in context:
                        _observe(self.ledger, sql, self.tenant, context["endpoint"], amount)

                return self.ledger.transition(
                    self.tenant, decision.tx, state, expected=decision.version, proof=ack, on_change=record,
                )
            except _DuplicateReference:
                pass
            except Conflict:
                raise
            except (TypeError, ValueError, RecursionError, OverflowError):
                pass
        if decision.status == "DISPATCHED":
            return self.ledger.uncertain(self.tenant, decision.tx, expected=decision.version, proof=ack)
        return decision

    def _finish(self, decision, quote, ack):
        try:
            return self._settle(decision, quote.amount, ack)
        except Exception as exc:
            # Even a storage failure after submission leaves DISPATCHED held for recover() and lookup.
            raise UnknownOutcome(decision.tx) from exc

    def pay(self, subject, quote, envelope, submit):
        """Trusted synchronous adapter. submit(tx, quote) must send once and return authoritative evidence."""
        if not callable(submit):
            raise TypeError("a payment adapter is required")
        decision, validity = self._dispatch(subject, quote, envelope)
        if validity is None:
            return decision
        try:
            ack = submit(decision.tx, quote)
        except Exception:
            ack = None
        return self._finish(decision, quote, ack)

    def reconcile(self, tx, lookup, *, min_age=IN_FLIGHT_SECONDS):
        """Trusted operator lookup only. Never resubmit the original credential.

        A payment sent less than min_age seconds ago may still arrive, so only a confirmation can settle it.
        """
        integer(min_age)
        with self.ledger.atomic(self.tenant) as (sql, now):
            row = self.ledger._get(sql, self.tenant, identifier(tx))
            context = json.loads(row["context"])
            if (
                row["status"] != "RECONCILIATION_REQUIRED"
                or row["bucket"] != self.budget.bucket or context.get("policy_sha256") != self.policy_sha256
                or context.get("mode") != "payguard"
            ):
                raise Conflict("no matching unresolved payment")
            decision = Decision(tx, row["status"], row["reason"], row["version"])
            in_flight = self.ledger._in_flight(sql, self.tenant, tx, now, min_age)
        try:
            ack = lookup(tx)
        except Exception:
            ack = None
        if in_flight and validate_ack(ack, tx, row["amount"]) == "FAILED":
            raise Conflict("request may still be in flight")
        return self._settle(decision, row["amount"], ack)
