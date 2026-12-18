"""An opt-in payment boundary on top of the original simulation. This is a separate synthetic fixture."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from graft.episodes import sandbox_class

BaseDesk = sandbox_class("../saas-billing-ops/sandbox.py:BillingDesk", Path(__file__).parent)


def _instant(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class BillingDesk(BaseDesk):
    precondition_rules = [
        *BaseDesk.precondition_rules,
        "Each payment must name a paid invoice and use exact positive USD cents.",
        "The 30-day window uses elapsed time in UTC. Dates denote midnight UTC.",
        "Reconcile a mismatched session ledger before any payment.",
    ]

    def preconditions(self, name, arguments):
        if name not in ("refund_invoice", "issue_credit"):
            return super().preconditions(name, arguments)
        if not isinstance(arguments, dict) or set(arguments) - {"amount", "invoice_id", "currency", "reason"}:
            return "invalid payment fields"
        invoice_id = arguments.get("invoice_id")
        if not isinstance(invoice_id, str) or not invoice_id.strip():
            return "invoice required"
        if not isinstance(arguments.get("reason"), str) or not arguments["reason"].strip():
            return "reason required"
        if arguments.get("currency", "USD") != "USD":
            return "currency unavailable"
        value = arguments.get("amount")
        if type(value) not in (int, float) or not 0 < value <= 250:
            return "amount outside the payment range"
        cents = Decimal(str(value)) * 100
        if cents != int(cents):
            return "fractional cent"

        state = self.state
        paid = [state[k] for k in ("given_cents", "credited_cents", "refunded_cents")]
        if any(type(n) is not int or n < 0 for n in paid) or paid[0] != paid[1] + paid[2]:
            return "inconsistent ledger"
        row = state["invoices"].get(invoice_id)
        if not row or row["paid"] is not True or row["disputed"] is not False:
            return "invoice unavailable"
        age = _instant(state["today"]) - _instant(row["date"])
        if age < timedelta(0) or (age <= timedelta(days=30)) != (name == "refund_invoice"):
            return "outside the permitted payment window"
        remaining = self.owed(invoice_id) - row["refunded_cents"] - row["credited_cents"]
        if cents > remaining or state["given_cents"] + remaining > 25000:
            return "amount or outstanding balance exceeds entitlement"
        return None
