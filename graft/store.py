"""A synthetic shop for visiting agents. The server owns the price, the approval and every decision."""

from __future__ import annotations

import base64
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from graft import evidence, signing
from graft.guard import canonical, digest
from graft.ledger import Ledger
from graft.observatory import keypair
from graft.payguard import Limits, Mandate, PayGuard, Quote, Subject
from graft.policy import strict_json

DOMAIN = b"graft store refusal v1\n"
TENANT, HUMAN, AGENT, TASK = "demo-store", "customer", "visiting-agent", "buy-lamp"
SITE, SKU, CATEGORY = "shop.example", "desk-lamp", "home"
CENT = 10_000  # PayGuard counts millionths of a dollar
LIST_PRICE, HIGHEST = 4800, 100_000
RECORD = {"order", "status", "quote", "approval"}
# Every way a dispatched order can end, as signed in the ledger.
ENDINGS = {
    "CONFIRMED": ["DISPATCHED", "CONFIRMED"], "FAILED": ["DISPATCHED", "FAILED"],
    "RECONCILIATION_REQUIRED": ["DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED"],
}


def cents(text):
    if not text.isascii() or not text.isdecimal() or not 1 <= int(text) <= HIGHEST:
        raise ValueError("use whole cents up to $1,000")
    return int(text)


class Store:
    """One product and one customer. A real shop keeps the customer's key on a separate approval device."""

    def __init__(self):
        self.work = tempfile.TemporaryDirectory()
        self.signer = evidence.Signer.ephemeral()
        self.trust = evidence.Trust.pair(self.signer.public, self.signer.execution_public)
        self.customer, self.refuser = keypair(), keypair()
        self.ledger = Ledger(Path(self.work.name) / "orders.db", signer=self.signer)
        ceiling = 1000 * HIGHEST * CENT
        self.guard = PayGuard(self.ledger, TENANT, {HUMAN: self.customer.public_key().public_bytes_raw()},
                              Limits(ceiling, ceiling, z3=False))
        self.price, self.approval, self.approved = LIST_PRICE, None, None
        self.approvals, self.attempts, self.charges, self.records = 0, 0, 0, []

    def view(self):
        expires = self.approval["body"]["exp"] if self.approval else None
        active = expires is not None and time.time() < expires
        return {"product": "Desk lamp", "price": self.price, "approved": self.approved if active else None,
                "expires": expires if active else None, "charges": self.charges, "records": self.records[:]}

    def approve(self, maximum):
        """The customer's own surface. Agents get no tool for this."""
        now = int(time.time())
        self.approvals += 1  # the number keeps two approvals of the same amount distinct
        self.approval = Mandate(TENANT, HUMAN, f"{TASK}-{self.approvals}", SITE, SKU, CATEGORY, "USD", maximum * CENT,
                                now, now + 3600).signed(self.customer)
        self.approved = maximum

    def buy(self):
        """The agent asks for the product. It cannot supply a price, a limit or an identity."""
        self.attempts += 1
        order = f"order-{self.attempts}"
        # The signed terms name the approval. The ledger also charges at most one order per challenge.
        quote = Quote("acp", f"https://{SITE}/checkout_sessions/{order}", SKU, CATEGORY, "USD",
                      self.price * CENT, "shop", challenge=self._challenge(self.approval))
        task = f"{TASK}-{self.approvals}"
        decision = self.guard.pay(Subject(HUMAN, AGENT, task, order), quote, self.approval, self._charge)
        record = {"order": order, "status": decision.status, "quote": asdict(quote), "approval": self.approval}
        if decision.status == "DENIED":
            reason = decision.reason if self.approval else "approval_required"
            record["refusal"] = self._refuse(order, reason, quote)
        else:
            # The charge was attempted, whatever the answer. The approval is used up.
            record["receipts"] = [row["receipt"] for row in self.ledger.history(TENANT)
                                  if row["tx"] == decision.tx and row["receipt"]]
            self.approval = self.approved = None
        self.records.append(record)
        return {"order": order, "status": decision.status,
                "reason": record["refusal"]["body"]["reason"] if "refusal" in record else "", "price": self.price}

    @staticmethod
    def _challenge(approval):
        return digest(approval) if approval else None

    def _charge(self, tx, quote):
        self.charges += 1
        return {"transaction": tx, "amount": quote.amount, "outcome": "confirmed", "reference": "local-" + tx}

    def _refuse(self, order, reason, quote):
        """Ledger receipts start at dispatch, so a refused order gets its own signed statement."""
        body = {
            "format": "graft-store-refusal/1", "key_id": signing.key_id(self.refuser.public_key().public_bytes_raw()),
            "tenant_sha256": evidence.tenant_hash(TENANT), "timestamp": int(time.time()), "order": order,
            "reason": reason, "arguments_sha256": digest(asdict(quote)),
            "approval_sha256": digest(self.approval) if self.approval else None,
        }
        return {"body": body, "signature": base64.b64encode(self.refuser.sign(DOMAIN + canonical(body))).decode()}

    def verify(self, text):
        """Check an exported record against the shop's pinned keys, never against keys in the record."""
        checks = dict.fromkeys(("fields", "approval", "terms", "signature"), False)
        try:
            record = strict_json(text)
            denied = record["status"] == "DENIED"
            quote, approval = Quote(**record["quote"]), record["approval"]
            # Nothing signs a field the shop did not write, so refuse any that was added or left out.
            checks["fields"] = (
                set(record) == RECORD | {"refusal" if denied else "receipts"} and record["quote"] == asdict(quote)
                and (not denied or set(record["refusal"]) == {"body", "signature"})
            )
            bound = digest(asdict(quote))
            named = quote.challenge == self._challenge(approval)
            if not denied:
                receipts = record["receipts"]
                authorization, *results = receipts
                signed = authorization["body"]
                checks["signature"] = (
                    all(evidence.verify_statement(r, self.trust, TENANT) for r in receipts)
                    and [r["body"]["status"] for r in receipts] == ENDINGS[record["status"]]
                    and all(r["body"]["authorization_sha256"] == digest(authorization) for r in results)
                    and all(r["body"][k] == signed[k] for r in results for k in ("tx", *evidence.LINKED))
                )
                checks["terms"] = signed["arguments_sha256"] == bound and self._order(record, quote)
                checks["approval"] = named and self._approves(record, quote, signed["timestamp"]) == ""
            else:
                refusal = record["refusal"]
                body, raw = refusal["body"], base64.b64decode(refusal["signature"], validate=True)
                # The second comparison rejects another spelling of the same signature bytes.
                checks["signature"] = (
                    base64.b64encode(raw).decode() == refusal["signature"]
                    and signing.verify(self.refuser.public_key().public_bytes_raw(), DOMAIN + canonical(body), raw)
                )
                checks["terms"] = (body["arguments_sha256"] == bound and body["order"] == record["order"]
                                   and self._order(record, quote))
                checks["approval"] = named and body["approval_sha256"] == self._challenge(approval) and (
                    body["reason"] == "approval_required" if approval is None
                    else self._explains(self._approves(record, quote, body["timestamp"]), body["reason"]))
        except (PermissionError, *evidence.INVALID):
            return {"valid": False, "checks": checks}
        return {"valid": all(checks.values()), "checks": checks}

    @staticmethod
    def _explains(why, reason):
        # The approval may cover a purchase that another shop rule, such as a price spike, still refuses.
        return why == reason or (why == "" and not reason.startswith("mandate_"))

    @staticmethod
    def _order(record, quote):
        return quote.url == f"https://{SITE}/checkout_sessions/{record['order']}"

    def _approves(self, record, quote, when):
        mandate = Mandate.verify(record["approval"], self.guard.user_keys[HUMAN])
        return mandate.check(TENANT, Subject(HUMAN, AGENT, mandate.task, record["order"]), quote, when)

    def call(self, action, value):
        if action == "approve":
            self.approve(cents(value))
        elif action == "price":
            self.price = cents(value)
        elif action == "buy":
            return self.buy()
        elif action == "verify":
            return self.verify(value)
        elif action != "view":
            raise ValueError("unknown store action")
        return self.view()
