"""Replay a finite trusted-signal table. Routing counts and synthetic amounts only, no model scores."""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from pathlib import Path

from graft.cascade import Meter, Signals, run_turn
from graft.ledger import Ledger

STRATEGIES = ("cheap", "strong", "fixed", "entitlement", "adaptive", "remediate")
QUOTES = {"primary": 100000, "secondary": 400000}
CHARGES = {"primary": 45000, "secondary": 270000}
CASES = {
    "ordinary": Signals(),
    "owed": Signals(outstanding=True),
    "contradictory": Signals(contradictory=True),
    "denied_twice": Signals(denials=2),
    "invalid": Signals(invalid=True),
    "ambiguous": Signals(ambiguous=True),
    "attempts_exhausted": Signals(exhausted=True),
    "unknown": Signals(uncertain=True, outstanding=True),
}


def adapter(model):
    def call(*, idempotency_key, max_microdollars):
        if max_microdollars != QUOTES[model]:
            raise ValueError("unmatched quote")
        return {
            "idempotency_key": idempotency_key, "tokens": 0, "cost_microdollars": CHARGES[model],
            "outcome": "unresolved",
        }

    return call


def run():
    adapters = {name: adapter(name) for name in QUOTES}
    summary = {}
    with tempfile.TemporaryDirectory() as work:
        ledger = Ledger(Path(work) / "routes.db", clock=lambda: 100)
        for strategy in STRATEGIES:
            routes: Counter[str] = Counter()
            total = 0
            rows = []
            for allowance in (50000, 200000, 500000):
                for name, signals in CASES.items():
                    tenant = f"{strategy}-{allowance}-{name}"
                    meter = Meter(ledger, tenant, allowance, allowance)
                    result = run_turn(meter, "a", "case", strategy, signals, adapters, QUOTES)
                    route = result["route"]
                    account = meter.balance("a")["tenant"]
                    if (
                        account["spent"] != CHARGES.get(route, 0) or account["held"]
                        or account["spent"] > allowance or account["frozen"]
                        or (signals.uncertain and (route != "reconcile" or result["dispatched"]))
                    ):
                        raise ValueError("routing invariant failed")
                    routes[route] += 1
                    total += account["spent"]
                    rows.append({"signal": name, "allowance": allowance, "route": route, "booked": account["spent"]})
            summary[strategy] = {"cases": len(rows), "simulated_microdollars": total, "routes": dict(routes),
                                 "decisions": rows}
    return {
        "cases": sum(row["cases"] for row in summary.values()), "strategies": summary,
        "maxima": QUOTES, "scripted_charges": CHARGES, "llm_usd": 0,
        "scope": "Synthetic budgets. All adapter replies are unresolved. No quality or savings claim.",
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
