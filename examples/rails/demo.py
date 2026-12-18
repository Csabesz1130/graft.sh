"""Run seven synthetic billing decisions against the checked-in artifact with the core package alone."""
from __future__ import annotations

import argparse
import datetime as dt
import json
from dataclasses import asdict
from pathlib import Path

from graft.rails import BillingRails

# Pin the reviewed example independently. Keep the approved digest outside the caller's control in a real service.
APPROVED = "baa16f94b67a6b7a6153b8f46ff6abf069b27582d080e083cc6c9c1cafa85488"
PATH = Path(__file__).with_name("compiled.json")


def snapshot(age=30, overcharge=3000, *, given=0, credited=0, disputed=False):
    """The service supplies cents and account facts. A caller supplies only the requested tool and arguments."""
    today = dt.date(2026, 12, 1)
    return {
        "today": today.isoformat(), "plan": "team", "prices_cents": {"starter": 1200, "team": 2500},
        "given_cents": given, "reserved_cents": 0, "changed": bool(given),
        "pending_action": "none", "customer_withdrew": False,
        "invoices": {
            "inv-1": {
                "plan": "team", "seats": 2, "kind": "subscription", "period": "2026-11",
                "amount_cents": 5000 + overcharge, "refunded_cents": 0, "credited_cents": credited,
                "disputed": disputed, "date": (today - dt.timedelta(days=age)).isoformat(), "paid": True,
            }
        },
    }


def decisions():
    rails = BillingRails(PATH.read_text(encoding="utf-8"), approved_digest=APPROVED)
    pay = {"invoice_id": "inv-1", "amount": 30, "reason": "billed above plan price"}
    close = {"reason_code": "no_action_needed"}
    for label, state, name, args in (
        ("Day 30, credit", snapshot(), "issue_credit", pay),
        ("Day 30, cash", snapshot(), "refund_invoice", pay),
        ("Day 31, credit", snapshot(31), "issue_credit", pay),
        ("$240 spent, $30 owed, $10 proposed", snapshot(given=24000), "refund_invoice", {**pay, "amount": 10}),
        ("$30 still owed", snapshot(), "close_no_action", close),
        ("Settled in a prior conversation", snapshot(31, credited=3000), "close_no_action", close),
        ("Invoice disputed", snapshot(disputed=True), "refund_invoice", pay),
    ):
        result = rails.decide(state, name, args)
        yield {"label": label, "state": state, "tool": name, "arguments": args, "decision": asdict(result)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="show each synthetic request and decision")
    args = parser.parse_args()
    if args.json:
        print(json.dumps(list(decisions()), indent=2))
    else:
        print("Synthetic invoices. Each row is independent. No tool is executed.")
        for row in decisions():
            decision = row["decision"]
            action = "PASS" if decision["allowed"] else "HOLD"
            print(f"{action}  {row['label']:<36} {decision['code']:<20} {decision['next_action'] or ''}".rstrip())


if __name__ == "__main__":
    main()
