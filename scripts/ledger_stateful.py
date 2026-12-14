"""Stateful SQLite differential test. Count committed economic transitions, not generated inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import hypothesis
from hypothesis import seed, settings
from hypothesis import strategies as st
from hypothesis.configuration import set_hypothesis_home_dir
from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

from graft.ledger import Budget, Conflict, Ledger

CHARGED = ("RESERVED", "DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED")
COUNTED = (*CHARGED, "EXPIRED", "CANCELLED", "FAILED", "CONFIRMED")
HISTOGRAM: Counter[str] = Counter()
STEPS: Counter[str] = Counter()
SCRATCH = Path(".graft-scratch")
LIMIT = 25


@dataclass
class Entry:
    tx: str
    cents: int
    expires: int
    status: str
    version: int = 1
    confirmed: int | None = None

    def change(self, status, now):
        self.version += 1
        self.status = status
        if status == "CONFIRMED":
            self.confirmed = now


class Book(RuleBasedStateMachine):
    """Two tenants, one account ID, generated time, TTL, amounts, retries and provider outcomes."""

    def __init__(self):
        super().__init__()
        self.work = tempfile.TemporaryDirectory(dir=SCRATCH)
        self.now = 1
        self.budget = Budget("same-customer", "USD.cent", LIMIT, 11)
        self.rows: dict[str, dict[str, Entry]] = {"a": {}, "b": {}}
        self.file = Path(self.work.name) / "trace.sqlite"
        self.ledger = Ledger(self.file, clock=lambda: self.now)
        self.observer = sqlite3.connect(self.file.as_uri() + "?mode=ro", uri=True, isolation_level=None)
        assert self.observer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        self.expected: Counter[str] = Counter()

    def used(self, items):
        return sum(
            i.cents
            for i in items.values()
            if i.status in CHARGED or (i.confirmed is not None and self.now - i.confirmed < 11)
        )

    def new(self, tenant, items, cents, ttl):
        key = str(len(items))
        status = "RESERVED" if self.used(items) + cents <= LIMIT else "DENIED"
        got = self.ledger.reserve(tenant, key, self.budget, cents, {"item": key}, ttl=ttl)
        assert got.status == status and got.version == 1 and not got.replay
        items[key] = Entry(got.tx, cents, self.now + ttl, status)
        self.expected[status] += 1
        STEPS["new"] += 1

    def advance(self, tenant, entry, variant):
        successors = {
            "RESERVED": ("CANCELLED", "DISPATCHED", "DISPATCHED"),
            "DISPATCHED": ("CONFIRMED", "FAILED", "UNKNOWN"),
            "UNKNOWN": ("RECONCILIATION_REQUIRED", "FAILED", "CONFIRMED"),
            "RECONCILIATION_REQUIRED": ("CONFIRMED", "FAILED", "CONFIRMED"),
        }
        next_status = successors[entry.status][variant]
        proof = None
        if next_status in ("FAILED", "CONFIRMED"):
            proof = {
                "transaction": entry.tx,
                "reference": "record",
                "amount": entry.cents,
                "outcome": "confirmed" if next_status == "CONFIRMED" else "not_applied",
            }
        got = self.ledger.transition(tenant, entry.tx, next_status, expected=entry.version, proof=proof)
        entry.change(next_status, self.now)
        assert got.status == entry.status and got.version == entry.version and not got.replay
        self.expected[next_status] += 1
        STEPS["advance"] += 1

    @rule(
        tenant=st.sampled_from(("a", "b")),
        delay=st.sampled_from((0, 0, 0, 0, 1, 2, 10, 11, 12)),
        operation=st.integers(0, 15),
        selection=st.integers(0, 127),
        variant=st.integers(0, 2),
        cents=st.integers(1, 15),
        ttl=st.integers(1, 30),
    )
    def transact(self, tenant, delay, operation, selection, variant, cents, ttl):
        items = self.rows[tenant]
        self.now += delay
        for item in items.values():
            if item.status == "RESERVED" and item.expires <= self.now:
                item.change("EXPIRED", self.now)
                self.expected["EXPIRED"] += 1
        active = [item for item in items.values() if item.status in CHARGED]
        if items and operation in (1, 2):
            key = str(selection % len(items))
            entry = items[key]
            if operation == 1:
                got = self.ledger.reserve(tenant, key, self.budget, entry.cents, {"item": key}, context={"agent": "B"})
                assert got.replay and (got.tx, got.status, got.version) == (entry.tx, entry.status, entry.version)
                STEPS["replay"] += 1
            else:
                try:
                    self.ledger.reserve(tenant, key, self.budget, entry.cents, {"item": key + "x"})
                except Conflict:
                    STEPS["changed_args_refused"] += 1
                else:
                    raise AssertionError("rebound key")
        elif active and operation >= 6:
            self.advance(tenant, active[selection % len(active)], variant)
        else:
            self.new(tenant, items, cents, ttl)
        # Each operation returns before a reader checks both committed rows and the public exposure total.
        used = self.ledger.exposure(tenant, self.budget.bucket)["used"]
        assert used == self.used(items) <= LIMIT
        persisted = self.observer.execute(
            "SELECT idem,tx,amount,status,version FROM graft_tx WHERE tenant=?", (tenant,)
        ).fetchall()
        assert len(items) == len(persisted)
        for key, tx, amount, status, version in persisted:
            entry = items[key]
            assert (entry.tx, entry.cents, entry.status, entry.version) == (tx, amount, status, version)

    def teardown(self):
        try:
            actual = Counter(dict(self.observer.execute("SELECT status,count(*) FROM graft_event GROUP BY status")))
            for status in (*COUNTED, "DENIED"):
                assert self.expected[status] == actual[status]
            assert actual["VALIDATED"] == actual["RESERVED"]
            assert actual["PROPOSED"] == actual["VALIDATED"] + actual["DENIED"]
            HISTOGRAM.update(actual)
            STEPS["traces"] += 1
        finally:
            self.observer.close()
            self.work.cleanup()


def run(goal):
    global SCRATCH
    SCRATCH = SCRATCH.resolve()
    SCRATCH.mkdir(mode=0o700, exist_ok=True)
    HISTOGRAM.clear()
    STEPS.clear()
    started = time.monotonic()
    seeds = []
    with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
        set_hypothesis_home_dir(tmp)
        while sum(HISTOGRAM[s] for s in COUNTED) < goal:
            seeds.append(81470 + len(seeds))
            batch = settings(max_examples=min(125, max(2, goal // 60)), stateful_step_count=80,
                             database=None, deadline=None, print_blob=True)
            test = get_state_machine_test(Book, settings=batch)
            seed(seeds[-1])(test)()
            if len(seeds) > 100:
                raise RuntimeError("transition target was not reached")
    return {
        "backend": "SQLite WAL, synchronous FULL",
        "sqlite": sqlite3.sqlite_version,
        "hypothesis": hypothesis.__version__,
        "seeds": seeds,
        "generated": dict(STEPS),
        "persisted_events": dict(sorted(HISTOGRAM.items())),
        "counted_statuses": COUNTED,
        "counted_transitions": sum(HISTOGRAM[s] for s in COUNTED),
        "target": goal,
        "seconds": round(time.monotonic() - started, 3),
        "ledger_sha256": hashlib.sha256(Path("graft/ledger.py").read_bytes()).hexdigest(),
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "model_mismatches": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, default=50_000)
    args = parser.parse_args()
    if args.target <= 0 or not __debug__ or Path(".graft-scratch").is_symlink():
        parser.error("require positive target, assertions enabled and a private scratch directory")
    print(json.dumps(run(args.target), indent=2))
