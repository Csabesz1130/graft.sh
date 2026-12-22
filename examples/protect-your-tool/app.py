"""Put a refund function behind graft: lose a reply, deliver the refund again, restart, reconcile.

Runs offline with a fake provider. It writes refunds.sqlite, provider.json and graft.log next to this file.
"""

import json
import logging
import subprocess
import sys
from pathlib import Path

from graft.protect import protect

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "refunds.sqlite"
logging.basicConfig(filename=HERE / "graft.log")  # why an outcome is unknown, for you and not for the agent

# ---- Your side: replace these with your order system and your payment provider. ----

ORDERS = {
    "A-17": {"customer": "customer-1", "total_cents": 4000, "delivered": True},
    "A-18": {"customer": "customer-1", "total_cents": 2500, "delivered": True},
    "A-19": {"customer": "customer-1", "total_cents": 9000, "delivered": False},
}


def look_up_order(args):
    """The facts graft checks. They come from your system of record, never from the model's text."""
    order = ORDERS[args["order_id"]]
    return {"facts": {"delivered": order["delivered"]}, "owed": order["total_cents"]}


def customer_of(args):
    """Whose limit counts. An agent that could name the customer could also pick one with room left."""
    return ORDERS[args["order_id"]]["customer"]


class FakeProvider:
    """Stands in for a payment API. It keeps its records in a file, so they survive a restart."""

    path = HERE / "provider.json"

    def refunds(self):
        return json.loads(self.path.read_text()) if self.path.exists() else []

    def refund(self, order_id, amount_cents, idempotency_key):
        if order_id == "A-18":
            return {"status": "declined", "code": "card_expired"}
        entry = {"id": f"re_{order_id}", "amount": amount_cents, "idempotency_key": idempotency_key}
        self.path.write_text(json.dumps([*self.refunds(), entry]))
        raise TimeoutError("the refund went through, the reply was lost")

    def find(self, idempotency_key):
        return next((r for r in self.refunds() if r["idempotency_key"] == idempotency_key), None)


provider = FakeProvider()

# ---- The protected tool. Register refund_order with your agent framework as usual. ----


@protect(policy=HERE / "policy.json", ledger=LEDGER, key="order_id", amount="amount_cents",
         account=customer_of, case=look_up_order, ignore=("reason",))
def refund_order(order_id: str, amount_cents: int, reason: str = "", idempotency_key: str = "") -> dict:
    """Refund an order in full."""
    reply = provider.refund(order_id, amount_cents, idempotency_key)
    if reply["status"] == "declined":
        return {"outcome": "declined", "reference": reply["code"]}
    return {"outcome": "confirmed", "reference": reply["id"], "amount": reply["amount"]}


def look_up_refund(item):
    """For reconcile(). Answer only what the provider's own record shows."""
    found = provider.find(item["idempotency_key"])
    return {"outcome": "confirmed", "reference": found["id"], "amount": found["amount"]} if found else None


# ---- The walk through. ----


def show(step, result):
    print(f"{step:<32} {result['status']:<24} {result['reason'] or result['reference'] or ''}", flush=True)


def after_restart():
    show("same refund after a restart", refund_order("A-17", 4000, reason="Third try"))
    print(f"{'waiting for you':<32} {[item['key'] for item in refund_order.unresolved()]}")
    for result in refund_order.reconcile(look_up_refund):
        show("reconcile with the provider", result)
    show("same refund once more", refund_order("A-17", 4000))
    show("same order, another amount", refund_order("A-17", 3000))
    show("card declined", refund_order("A-18", 2500))
    show("order not delivered", refund_order("A-19", 9000))
    print(f"\nRefunds at the provider: {len(provider.refunds())}")


def main():
    if "--after-restart" in sys.argv:
        return after_restart()
    if provider.path.exists():
        sys.exit("This folder has files from an earlier run. Start over with: rm refunds.sqlite* provider.json")
    show("refund, reply lost", refund_order("A-17", 4000, reason="Arrived broken"))
    show("same refund, new wording", refund_order("A-17", 4000, reason="Customer says it broke"))
    subprocess.run([sys.executable, __file__, "--after-restart"], check=True)


if __name__ == "__main__":
    main()
