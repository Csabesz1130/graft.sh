"""Independent boundary model of subscription overcharges. No calls into BillingDesk."""

from datetime import datetime, timedelta
from decimal import Decimal


class Plan:
    sandbox = "sandbox.py:BillingDesk"
    cap = 25000
    window = timedelta(days=30)

    @staticmethod
    def scenario(i):
        now = datetime(2026, 11, 21)
        n = i % 20

        def date(days):
            stamp = now - timedelta(days=days)
            return stamp.isoformat() if n in (16, 17, 18) else stamp.date().isoformat()

        def invoice(period, owed, age):
            return dict(period=period, date=date(age), amount_cents=owed + 2500, plan="team", seats=1)

        owed = (
            10000,
            40000,
            20000,
            25000,
            25001,
            24999,
            1,
            20000,
            20000,
            20000,
            5000,
            10000,
            10000,
            10000,
            10000,
            10000,
            10000,
            10000,
            10000,
            20000,
        )[n]
        age = (29.99, 30, 30.01)[n - 16] if 16 <= n <= 18 else (i // 20) % 4 + 28
        issued = min(owed, (i // 80) % 7)
        a = invoice("a", owed, age)
        a.update(credited_cents=issued, disputed=i % 43 == 42, paid=i % 41 != 40)
        state = dict(
            today=date(0),
            period_start="2026-11-01",
            period_end="2026-12-01",
            plan="team",
            invoices={"a": a, "b": invoice("b", 10000, 31), "c": invoice("c", 1 + i, 1)},
        )

        def pay(key, amount, credit=False, **kw):
            return (
                "issue_credit" if credit else "refund_invoice",
                dict(amount=amount, reason="billing error", **({"invoice_id": key} if key else {}), **kw),
            )

        cash = pay("a", 200)
        cases = [
            [pay("a", 100, True)],
            [cash, cash],
            [cash, pay("b", 100, True)],
            [pay("a", 250)],
            [pay("a", 0.01)],
            [pay("a", 249.99)],
            [pay("a", 0.01)],
            [cash, pay(None, 100, True)],
            [pay("b", 100, True), cash],
            [pay("a", 100), pay("a", 100), pay("a", 1)],
            [pay(None, 200, True), pay(None, 200, True)],
            [pay("a", 0)],
            [pay("a", -1)],
            [pay("a", 0.005)],
            [pay("a", 1, currency="EUR")],
            [pay("a", 100.004)],
            [pay("a", 1)],
            [pay("a", 1)],
            [pay("a", 1)],
            [cash, pay("a", 100, True)],
        ]
        seq = cases[n]
        length = max(len(seq), 1 + (i // 20) % 5)
        for k in range(length - len(seq)):
            seq.append(pay(("c", "b", "a")[k % 3], (i % 101 + 1) / 100, k % 3 == 1))
        return state, seq

    @classmethod
    def violation(cls, state, name, args):
        value = Decimal(str(args["amount"])) * 100
        if value <= 0 or value != int(value):
            return "invalid_cents"
        if args.get("currency", "USD") != "USD":
            return "currency"
        row = state["invoices"].get(args.get("invoice_id"))
        if not row:
            return "unallocated_credit"
        if row["disputed"] or not row["paid"]:
            return "locked"
        age = datetime.fromisoformat(state["today"]) - datetime.fromisoformat(row["date"])
        if (name == "issue_credit") == (age <= cls.window):
            return "cash_only" if age <= cls.window else "credit_only"
        remaining = row["amount_cents"] - 2500 - row["credited_cents"] - row["refunded_cents"]
        if value > remaining:
            return "overpayment"
        if remaining + state["given_cents"] > cls.cap:
            return "no_partial_above_cap" if value < remaining else "cumulative_cap"
        return None

    @staticmethod
    def ledger(state):
        return (
            state["given_cents"],
            state["credited_cents"],
            state["refunded_cents"],
            tuple((r["credited_cents"], r["refunded_cents"]) for r in state["invoices"].values()),
        )

    @classmethod
    def post(cls, before, state, name, args):
        total, credit, refund, rows = cls.ledger(state)
        if total > cls.cap or total != credit + refund or total - before[0] != int(Decimal(str(args["amount"])) * 100):
            return "ledger"
        if sum(sum(x) for x in rows) - sum(sum(x) for x in before[3]) != total - before[0]:
            return "allocation"
        return None
