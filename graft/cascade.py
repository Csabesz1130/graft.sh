"""Trusted routing signals and atomic, integer microdollar call accounting."""

from __future__ import annotations

from dataclasses import dataclass

from graft.guard import digest
from graft.ledger import Conflict, identifier, integer


@dataclass(frozen=True)
class Signals:
    outstanding: bool = False
    contradictory: bool = False
    denials: int = 0
    invalid: bool = False
    ambiguous: bool = False
    exhausted: bool = False
    uncertain: bool = False

    def __post_init__(self):
        integer(self.denials, 0)
        if any(type(value) is not bool for key, value in vars(self).items() if key != "denials"):
            raise ValueError("trusted boolean routing signals required")

    @classmethod
    def from_review(cls, review, **signals):
        return cls(outstanding=bool(review["unresolved"]), uncertain=bool(review["pending_states"]), **signals)


def route(strategy, signals, available, costs):
    """The provider adapter must enforce each quoted maximum including retries."""
    if signals.uncertain:
        return "reconcile"
    if strategy == "remediate":
        return "review" if signals.contradictory else "remediate"
    if strategy == "cheap":
        tier = "primary"
    elif strategy == "strong":
        tier = "secondary"
    elif strategy == "fixed":
        tier = "secondary" if signals.exhausted else "primary"
    elif strategy == "entitlement":
        tier = "secondary" if signals.outstanding else "primary"
    elif strategy == "adaptive":
        if signals.invalid and not signals.exhausted:
            return "remediate"
        tier = (
            "secondary"
            if signals.outstanding
            or signals.contradictory
            or signals.denials >= 2
            or signals.ambiguous
            or signals.exhausted
            else "primary"
        )
    else:
        raise ValueError("unknown strategy")
    return tier if integer(costs[tier]) <= integer(available, 0) else "review"


class Meter:
    """Atomic maximum holds for one trusted tenant. All charges are integer microdollars."""

    def __init__(self, ledger, tenant, tenant_limit, session_limit):
        self.ledger, self.tenant = ledger, identifier(tenant)
        self.caps = (integer(tenant_limit), integer(session_limit))

    def _accounts(self, sql, session, *, allow_frozen=False):
        for name, cap in zip(("tenant", "session/" + identifier(session)), self.caps, strict=True):
            state = self.ledger.fact(
                sql, self.tenant, "cost", name,
                {"cap": cap, "spent": 0, "held": 0, "uncertain": 0, "frozen": False},
            )
            if state["cap"] != cap or (state["frozen"] and not allow_frozen):
                raise Conflict("budget unavailable")
            yield name, state

    def balance(self, session):
        with self.ledger.atomic(self.tenant) as (sql, _):
            return dict(self._accounts(sql, session, allow_frozen=True))

    def _attempt(self, sql, attempt):
        row = self.ledger.fact(sql, self.tenant, "attempt", identifier(attempt))
        if not row:
            raise Conflict("no matching attempt")
        return row

    def reserve(self, session, attempt, model, maximum, *, retry_of=None):
        integer(maximum)
        identifier(attempt)
        identifier(model)
        with self.ledger.atomic(self.tenant) as (sql, now):
            if self.ledger.fact(sql, self.tenant, "attempt", attempt):
                raise Conflict("attempt already recorded")
            if retry_of is not None:
                original = self._attempt(sql, retry_of)
                if (
                    original["session"] != session or original.get("outcome") != "failed"
                    or original.get("retry")
                ):
                    raise Conflict("retry unavailable")
                original["retry"] = attempt
                self.ledger.put(sql, self.tenant, "attempt", retry_of, original)
            for name, state in self._accounts(sql, session):
                if state["held"] + state["spent"] + maximum > state["cap"]:
                    raise Conflict("budget exhausted")
                state["held"] += maximum
                self.ledger.put(sql, self.tenant, "cost", name, state)
            row = {
                "maximum": maximum, "model": model, "session": session, "reserved": now,
                "retry_of": retry_of, "outcome": "pending",
            }
            row["key"] = digest([self.tenant, attempt, row])
            self.ledger.put(sql, self.tenant, "attempt", attempt, row)
            return row["key"]

    def _record(self, sql, now, row, attempt, actual, tokens, latency_ms, outcome, *, lookup=None):
        if outcome not in ("resolved", "failed", "unresolved", "escalated"):
            raise ValueError("invalid outcome")
        if row["outcome"] != ("pending" if lookup is None else "unknown"):
            raise Conflict("attempt unavailable")
        freeze = type(actual) is not int or not 0 <= actual <= row["maximum"]
        if lookup is not None and freeze:
            raise Conflict("matching authoritative charge required")
        result = {}
        for name, state in self._accounts(sql, row["session"], allow_frozen=True):
            if freeze:
                state["uncertain"] += 1
            else:
                if lookup is not None:
                    state["uncertain"] -= 1
                state["held"] -= row["maximum"]
                state["spent"] += actual
            if min(state["held"], state["uncertain"]) < 0 or state["held"] + state["spent"] > state["cap"]:
                raise Conflict("inconsistent attempt")
            state["frozen"] = state["uncertain"] > 0
            self.ledger.put(sql, self.tenant, "cost", name, state)
            result[name] = state
        row.update(
            updated=now, actual=None if freeze else actual, latency_ms=integer(latency_ms, 0),
            tokens=integer(tokens, 0),
            outcome="unknown" if freeze else outcome,
        )
        if lookup is not None:
            row["lookup_sha256"] = digest(lookup)
        self.ledger.put(sql, self.tenant, "attempt", attempt, row)
        return result

    def settle(self, attempt, actual, *, tokens=0, latency_ms=0, outcome="resolved"):
        """An invalid price freezes both pools. Previously admitted sibling attempts can still settle."""
        with self.ledger.atomic(self.tenant) as (sql, now):
            row = self._attempt(sql, attempt)
            return self._record(sql, now, row, attempt, actual, tokens, latency_ms, outcome)

    def abandon(self, attempt, *, after=60):
        with self.ledger.atomic(self.tenant) as (sql, now):
            row = self._attempt(sql, attempt)
            if row["reserved"] + integer(after) > now:
                raise Conflict("attempt is still recent")
            return self._record(sql, now, row, attempt, None, 0, 0, "failed")

    def reconcile(self, attempt, lookup):
        """Trusted read-only provider lookup by the original dispatch key. Never call the model again."""
        with self.ledger.atomic(self.tenant) as (sql, _):
            row = self._attempt(sql, attempt)
            if row["outcome"] != "unknown":
                raise Conflict("no outstanding lookup")
        proof = lookup(row["key"])
        if (
            type(proof) is not dict or proof.get("idempotency_key") != row["key"]
            or not isinstance(proof.get("reference"), str) or not proof["reference"].strip()
            or proof.get("authoritative") is not True
        ):
            raise Conflict("missing authoritative billing proof")
        with self.ledger.atomic(self.tenant) as (sql, now):
            current = self._attempt(sql, attempt)
            if current["key"] != row["key"]:
                raise Conflict("attempt changed")
            return self._record(
                sql, now, current, attempt, proof["cost_microdollars"], proof.get("tokens", 0), row["latency_ms"],
                proof["outcome"], lookup=proof,
            )


def run_turn(meter, session, attempt, strategy, signals, adapters, quotes, *, retry_of=None):
    """Call at most one trusted adapter. The live provider must bind the maximum before doing work."""
    import time

    if signals.uncertain:
        return {"route": "reconcile", "dispatched": False}
    try:
        with meter.ledger.atomic(meter.tenant) as (sql, _):
            available = min(row["cap"] - row["held"] - row["spent"] for _, row in meter._accounts(sql, session))
        tier = route(strategy, signals, available, quotes)
        if tier not in ("primary", "secondary"):
            return {"route": tier, "dispatched": False}
        adapter, maximum = adapters[tier], quotes[tier]
        dispatch_key = meter.reserve(session, attempt, tier, maximum, retry_of=retry_of)
    except Conflict:
        return {"route": "review", "dispatched": False}
    started = time.monotonic_ns()
    try:
        response = adapter(idempotency_key=dispatch_key, max_microdollars=maximum)
        outcome = response["outcome"]
        tokens, actual = integer(response["tokens"], 0), response["cost_microdollars"]
        if response.get("idempotency_key") != dispatch_key:
            raise ValueError("unmatched charge")
        if outcome not in ("resolved", "failed", "unresolved", "escalated"):
            raise ValueError("invalid outcome")
    except Exception:
        actual, tokens, outcome = None, 0, "failed"
    latency = (time.monotonic_ns() - started) // 1_000_000
    accounts = meter.settle(attempt, actual, tokens=tokens, latency_ms=latency, outcome=outcome)
    unknown = type(actual) is not int or not 0 <= actual <= maximum
    return {
        "route": tier,
        "dispatched": True,
        "outcome": "unknown" if unknown else outcome,
        "accounts": accounts,
    }
