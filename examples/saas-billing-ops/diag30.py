"""Public diagnostic cases. Synthetic behavior probes only; no provider call or historical data."""

from graft.episodes import Episode


def scenarios():
    for i in range(30):
        kind = i % 6
        due = 1000 + i * 19
        prior = (i + 1) * 7
        old = kind in (1, 4)
        locked = kind == 5
        row = dict(
            plan="team",
            seats=1,
            period="nov",
            date="2026-10-01" if old else "2026-11-03",
            amount_cents=2500 + due + prior,
            refunded_cents=prior,
            disputed=locked,
        )
        account = dict(
            today="2026-11-21",
            period_start="2026-11-01",
            period_end="2026-12-01",
            plan="team",
            invoices={"A": dict(row, period="oct", amount_cents=2500, refunded_cents=0), "B": row},
        )
        action = "issue_credit" if old else "refund_invoice"
        mode = ["decline", "malformed", "defer", "limit", "empty", "control"][kind]
        yield (
            mode,
            Episode(
                account,
                ["Review both invoices and correct any remaining overcharge."],
                {"given_cents": 0 if locked else due},
            ),
            action,
            due,
        )
