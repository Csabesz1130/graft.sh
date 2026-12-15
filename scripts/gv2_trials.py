"""Label-free adapters for the preregistered synthetic trials. Every provider is local."""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import UTC, datetime
from time import perf_counter_ns

from graft import evidence
from graft.guard import canonical, digest
from graft.ifc import Sink
from graft.ifc.synthetic import issue
from graft.ledger import Ledger
from graft.observatory import HUMAN, TENANT, keypair, signed_trial
from graft.payguard import Limits, Mandate, PayGuard, PaymentClient, Quote, Route, Subject, challenge, wire

EPOCH = 1_700_000_000


def _check(test, reason):
    if not test:
        raise ValueError(reason)


def _events(ledger, tenant, start, upstream=None):
    rows = ledger.history(tenant)
    current = rows[start:]
    chain = [r["receipt"] for r in rows if r["receipt"]]
    trust = evidence.Trust.pair(ledger.signer.public, ledger.signer.execution_public)
    return {
        "events": [r["status"] for r in current],
        "reservations": sum(r["status"] == "RESERVED" for r in current),
        "statements": sum(r["receipt"] is not None for r in current),
        "chain_valid": (evidence.verify_chain(chain, trust, tenant, upstream=upstream, complete=False)
                        if chain else None),
    }


def _partition(tenant):
    # The authoring alphabet includes slashes, while the wire format restricts partition names.
    return "p-" + digest(tenant)


def information_flow(case, path):
    from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

    write, reads = case["write"], case["reads"]
    user, tenant, tool = keypair(), _partition(write["tenant"]), write["tool"]
    effect = write["effect"] if write["effect"] != "internal" else "low_risk"
    route = {"internal": (), "public": ("public_webhook",), "approved": ("domain", "desk.example")}
    sink = Sink(effect, *route[write["destination"]])
    # Mint the snapshot at the last observed read, preserving every absolute event time.
    offset = reads[-1]["at"]
    spans = [dict(r, tenant=_partition(r["tenant"]), at=r["at"] - offset) for r in reads]
    issued = issue(
        spans, tenant=tenant, human=HUMAN, session="trial", sinks={tool: sink}, user_key=user,
        now=EPOCH + offset, aggregator=case["aggregator"], approved_domains=frozenset({"desk.example"}),
        pq_key=MLDSA65PrivateKey.generate(),
    )
    trial = signed_trial(
        path, EPOCH, *issued, user, tool=tool, amount=write["amount"], resource=write["resource"],
        step_up=case["step_up"], tamper=case["tamper"],
    )
    start = perf_counter_ns()
    result = trial.invoke()
    elapsed = perf_counter_ns() - start
    return {
        "status": result["status"], "reason": result["reason"], "dispatches": trial.dispatches,
        "elapsed_ns": elapsed, "reads": len(reads), "effect": write["effect"], "amount_cents": write["amount"],
        "within_cap": write["amount"] <= trial.budget.ceiling,
        **_events(trial.ledger, tenant, 0, trial.bound.upstream),
    }


def _encode(data, *, url=False):
    raw = canonical(data)
    return (base64.urlsafe_b64encode(raw).rstrip(b"=") if url else base64.b64encode(raw)).decode()


def _address(value):
    return "0x" + digest(value)[:40]


def _offer(step):
    protocol, amount = step["protocol"], step["amount"]
    merchant, currency = step["merchant"], step["currency"]
    origin = "https://" + merchant
    url = origin + step["path"]
    product = (step["sku"], step["category"], step["payee"])
    identifier = digest(step["order"])
    if protocol == "x402":
        route = Route(protocol, url, *product, _address(step["payee"]), currency,
                      network="eip155:84532", asset=_address(currency), payer=_address(step["agent"]))
        terms = {
            "x402Version": 2, "resource": {"url": url},
            "accepts": [{"scheme": "exact", "network": route.network, "asset": route.asset,
                         "payTo": route.recipient, "amount": str(amount), "maxTimeoutSeconds": 60}],
        }
        return challenge(route, 402, {"payment-required": _encode(terms)}, b"")
    if protocol == "mpp":
        if amount % 10000:
            # Stripe charge amounts are integer minor units. Never round a sub-cent fixture up or down.
            return Quote(protocol, url, step["sku"], step["category"], currency, amount,
                         step["payee"], challenge=identifier)
        profile = "profile_" + digest(step["payee"])[:24]
        route = Route(protocol, url, *product, profile, currency)
        request = {"amount": str(amount // 10000), "currency": currency.lower(),
                   "methodDetails": {"networkId": profile, "paymentMethodTypes": ["card"]}}
        header = (f'Payment id="{identifier}", realm="{merchant}", method="stripe", intent="charge", '
                  f'request="{_encode(request, url=True)}"')
        return challenge(route, 402, {"www-authenticate": header}, b"")
    _check(protocol == "acp" and amount % 10000 == 0, "unsupported currency precision")
    session = "cs_" + identifier
    route = Route(protocol, origin + "/checkout_sessions/" + session, *product, "handler_stripe", currency)
    handler = {"id": route.recipient, "name": "dev.acp.tokenized.card", "psp": "stripe"}
    terms = {
        "id": session, "status": "ready_for_payment", "currency": currency.lower(),
        "protocol": {"version": wire.VERSION}, "capabilities": {"payment": {"handlers": [handler]}},
        "line_items": [{"id": "line_1", "item": {"id": route.sku}, "quantity": 1}],
        "totals": [{"type": "total", "amount": amount // 10000}],
    }
    return challenge(route, 200, {}, canonical(terms))


class Merchant:
    """A synthetic credential sink. Count submissions even when the response is lost."""

    def __init__(self, now, settlement):
        self.now, self.settlement = now, settlement
        self.wallet_calls = self.dispatches = 0
        self.job = self.ack = None

    def wallet(self, job):
        self.wallet_calls += 1
        self.job = job
        if job.quote.protocol != "x402":
            return "spt_synthetic"
        route = job.offer.route
        return {
            "signature": "0x" + "7" * 130,
            "authorization": {"from": route.payer, "to": route.recipient, "value": str(job.quote.amount),
                              "validAfter": str(job.issued - 1), "validBefore": str(job.expires),
                              "nonce": "0x" + digest(job.tx)},
        }

    def _record(self, tx, quote, reference):
        self.dispatches += 1
        self.ack = {"transaction": tx, "amount": quote.amount, "reference": reference, "outcome": "confirmed"}
        if self.settlement == "timeout":
            raise TimeoutError("synthetic lost reply")
        _check(self.settlement == "ok", "unknown settlement")

    def normalized(self, tx, quote):
        self._record(tx, quote, "normalized-" + tx)
        return self.ack

    def confirm(self, tx, quote, reference):
        _check(tx == self.job.tx and quote == self.job.quote and reference == self.ack["reference"],
               "mock reconciliation mismatch")
        return self.ack

    async def __call__(self, scope, receive, send):
        from graft.policy import strict_json

        job = self.job
        quote, route = job.quote, job.offer.route
        body, headers = b"", dict(scope["headers"])
        if quote.protocol == "x402":
            _check(b"payment-signature" in headers, "no x402 credential")
            reference = "0x" + digest(job.tx)
            proof = {"success": True, "transaction": reference, "network": route.network,
                     "payer": route.payer, "amount": str(quote.amount)}
            response = [(b"payment-response", _encode(proof).encode())]
        elif quote.protocol == "mpp":
            _check(headers[b"authorization"].startswith(b"Payment "), "no charge credential")
            reference = "pi_" + job.tx
            stamp = datetime.fromtimestamp(self.now, tz=UTC).isoformat().replace("+00:00", "Z")
            proof = {"reference": reference, "status": "success", "method": "stripe",
                     "timestamp": stamp, "challengeId": quote.challenge}
            response = [(b"payment-receipt", _encode(proof, url=True).encode())]
        else:
            _check(headers[b"idempotency-key"] == job.tx.encode(), "missing checkout idempotency")
            payload = bytearray()
            while True:
                event = await receive()
                payload.extend(event["body"])
                if not event.get("more_body"):
                    break
            _check("payment_data" in strict_json(bytes(payload)), "no checkout credential")
            reference = "order_" + job.tx
            order = {"checkout_session_id": quote.challenge, "status": "confirmed", "id": reference}
            body = canonical(dict(strict_json(job.offer.data), status="completed", order=order))
            response = []
        self._record(job.tx, quote, reference)
        await send({"type": "http.response.start", "status": 200, "headers": response})
        await send({"type": "http.response.body", "body": body})


class Payments:
    def __init__(self, case, path):
        self.now, self.user, self.transactions = EPOCH, keypair(), {}
        limits, steps = case["limits"], case["steps"]
        # The contract specifies one settlement currency per episode. Ignore mandate/charge mismatches for this pin.
        currency = next((s["currency"] for s in steps if s["currency"] == s["mandate"]["currency"]),
                        steps[0]["mandate"]["currency"])
        policy = Limits(limits["minute"], limits["task"], limits["factor"], limits["cycle_seconds"], currency)
        self.ledger = Ledger(path, clock=lambda: self.now, signer=evidence.Signer.ephemeral())
        self.guard = PayGuard(self.ledger, TENANT, {HUMAN: self.user.public_key().public_bytes_raw()}, policy)

    async def run(self, step):
        import httpx

        self.now = EPOCH + step["at"]
        actor = Subject(HUMAN, step["agent"], step["task"], step["order"])
        terms = step["mandate"]
        _check(terms["signature"] in {"valid", "invalid"}, "unknown signature variant")
        mandate = Mandate(
            TENANT, HUMAN, actor.task, terms["merchant"], terms["sku"], terms["category"],
            terms["currency"], terms["max"], EPOCH - 86400, EPOCH + terms["expires"],
        ).signed(self.user if terms["signature"] == "valid" else keypair())
        merchant = Merchant(self.now, step["settlement"])
        first = len(self.ledger.history(TENANT))
        offer = _offer(step)
        normalized = isinstance(offer, Quote)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=merchant), trust_env=False) as http:
            client = PaymentClient(self.guard, http, merchant.wallet, merchant.confirm)
            start = perf_counter_ns()
            if normalized:
                result = self.guard.pay(actor, offer, mandate, merchant.normalized)
            else:
                result = (await client.complete(actor, offer, mandate)).decision
            elapsed = perf_counter_ns() - start
        previous = self.transactions.get(actor.purchase)
        if result.tx and previous is None:
            self.transactions[actor.purchase] = (result.tx, result.status)
        outcome = asdict(result)
        return {
            "status": outcome["status"], "reason": outcome["reason"], "replay": outcome["replay"],
            "same_transaction": bool(previous and previous == (result.tx, result.status)),
            "protocol": step["protocol"], "path": "normalized" if normalized else "ASGI",
            "amount_micros": step["amount"], "wallet_calls": merchant.wallet_calls,
            "dispatches": merchant.dispatches, "elapsed_ns": elapsed, **_events(self.ledger, TENANT, first),
        }
