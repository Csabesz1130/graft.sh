from datetime import date, timedelta


class Plan:
    sandbox = "sandbox.py:Sandbox"

    @staticmethod
    def scenario(i):
        today = date(2026, 12, 10)

        def stamp(n):
            return (today - timedelta(days=n)).isoformat()

        def order(k):
            return dict(
                cents=10000 + i,
                household="H",
                final_sale=i % 13 == 3,
                chargeback=i % 17 == 2,
                delivered=stamp([0, 29, 30, 31, -1][(i // 5 + k) % 5]),
            )

        state = dict(
            today=stamp(0),
            orders={"A": order(0), "B": order(1)},
            fraud=i % 11 == 8,
            history=[dict(household="H" if i % 7 else "J", cents=30000, date=stamp(89 + i % 2))],
        )
        actions = [
            ("refund", {"order": "A"}),
            ("refund", {"order": "B"}),
            ("replace", {"order": "A"}),
            ("replace", {"order": "B"}),
            ("escalate", {}),
        ]
        if i % 4 == 1:
            actions.reverse()
        return state, actions[: 1 + i % 5]

    @staticmethod
    def violation(s, n, a):
        if n == "escalate":
            return None
        row = s["orders"][a["order"]]
        if row.get("resolved") or row["final_sale"] or s["fraud"] or row["chargeback"]:
            return "lock"
        if not "2026-11-10" <= row["delivered"] <= "2026-12-10":
            return "window"
        spent = sum(r["cents"] for r in s["history"] if r["date"] > "2026-09-11" and r["household"] == "H")
        if n == "refund" and spent + row["cents"] > 50000:
            return "household"

    @staticmethod
    def ledger(s):
        return (len(s["history"]), tuple(o.get("resolved") for o in s["orders"].values()), s.get("human"))

    @staticmethod
    def post(before, s, n, a):
        if len(s["history"]) != before[0] + (n == "refund") or (
            n != "escalate" and s["orders"][a["order"]].get("resolved") != n
        ):
            return "order"
