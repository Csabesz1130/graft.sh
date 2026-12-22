"""Portable adapter contract. The optional PostgreSQL run must use an isolated test database."""

import multiprocessing
import os
import random
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from graft.ledger import IN_FLIGHT_SECONDS, Budget, Conflict, Ledger


def open_together(root, gate, rounds):
    for number in range(rounds):
        gate.wait(30)
        Ledger(Path(root) / f"new-{number}.sqlite")


def crash_after_commit(path):
    if isinstance(path, str):
        from scripts.postgres_contract import isolated

        path = isolated(path)
    ledger = Ledger(path, clock=lambda: 100)
    ledger.reserve("alpha", "crash", Budget("customer-1", "USD.cent", 25000, 30), 20000, {"invoice": 1}, ttl=3)
    os._exit(79)  # Simulate abrupt process exit, without normal interpreter teardown.


class LedgerContract:
    def setUp(self):
        self.now = 100
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.target = Path(self.temp.name) / "reservations.db"
        self.crash_target = self.target
        self.observed = {}
        self.setup_backend()
        self.budget = Budget("customer-1", "USD.cent", 25000, 30)
        self.ledger = self.open()

    def setup_backend(self):
        pass

    def open(self):
        return Ledger(self.target, clock=lambda: self.now)

    def reserve(self, key="k", amount=20000, tenant="alpha", **kw):
        return self.ledger.reserve(tenant, key, self.budget, amount, {"invoice": 1}, **kw)

    def move(self, d, state, proof=None):
        return self.ledger.transition("alpha", d.tx, state, expected=d.version, proof=proof)

    def evidence(self, decision, amount=20000, outcome="confirmed"):
        return {"transaction": decision.tx, "amount": amount, "outcome": outcome, "reference": "provider-123"}

    def used(self):
        return self.ledger.exposure("alpha", "customer-1")["used"]

    def race(self, n, amount, quota):
        # Synchronized, blocked I/O clients. Each reserve opens its own SQL connection.
        workers = min(n, max(2, int(os.environ.get("GRAFT_TEST_WORKERS", "3"))))
        rendezvous = threading.Barrier(workers, timeout=15)

        def request(index):
            if index < workers:
                rendezvous.wait()
            return self.reserve(str(index), amount, context={"agent": str(index)}).status

        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(request, range(n)))
        self.assertEqual(outcomes.count("RESERVED"), quota)
        self.assertEqual(outcomes.count("DENIED"), n - quota)
        self.assertEqual(self.used(), quota * amount)
        self.observed = {
            "clients": n, "reserved": outcomes.count("RESERVED"), "denied": outcomes.count("DENIED"),
            "each": amount, "used": self.used(), "cap": self.budget.ceiling,
        }

    def test_two_agents_share_refund_cap(self):
        self.race(2, 20000, 1)

    def test_ten_quota_contenders(self):
        self.race(10, 5000, 5)

    def test_restart_before_dispatch(self):
        old = self.reserve(ttl=3)
        self.now += 3
        self.ledger = self.open()
        self.assertEqual(self.move(old, "DISPATCHED").status, "EXPIRED")
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.reserve("replacement").status, "RESERVED")

    def test_lost_provider_response(self):
        call = self.reserve(dispatch=True)
        self.now += IN_FLIGHT_SECONDS - 1
        self.assertEqual(self.ledger.recover("alpha"), [], "the provider call may still be running")
        self.now += 1
        self.ledger = self.open()
        (lookup,) = self.ledger.recover("alpha")
        self.assertEqual((lookup.tx, lookup.status), (call.tx, "RECONCILIATION_REQUIRED"))
        self.assertEqual(self.ledger.recover("alpha"), [])
        self.observed["status_after_recovery"] = lookup.status
        self.assertEqual(self.reserve("next").status, "DENIED")
        self.assertTrue(self.reserve(dispatch=True).replay)
        self.assertEqual([x["status"] for x in self.ledger.history("alpha")][4:6],
                         ["UNKNOWN", "RECONCILIATION_REQUIRED"])
        self.move(lookup, "CONFIRMED", self.evidence(lookup))
        self.observed["dispatches"] = sum(x["status"] == "DISPATCHED" for x in self.ledger.history("alpha"))
        self.assertEqual(self.observed["dispatches"], 1)
        self.assertEqual(self.used(), 20000)

    def test_retry_completed(self):
        call = self.reserve(dispatch=True)
        self.move(call, "CONFIRMED", self.evidence(call))
        duplicate = self.reserve(dispatch=True)
        self.assertEqual((duplicate.status, duplicate.replay, duplicate.tx), ("CONFIRMED", True, call.tx))
        self.assertEqual(
            [e["status"] for e in self.ledger.history("alpha")],
            ["PROPOSED", "VALIDATED", "RESERVED", "DISPATCHED", "CONFIRMED"],
        )

    def test_key_substitution(self):
        self.reserve()
        with self.assertRaises(Conflict):
            self.reserve(amount=1)
        with self.assertRaises(Conflict):
            self.ledger.reserve("alpha", "k", self.budget, 20000, {"invoice": 2})

    def test_window_boundary(self):
        call = self.reserve(dispatch=True)
        self.now += 31
        self.assertEqual(self.used(), 20000)
        self.move(call, "CONFIRMED", self.evidence(call))
        self.now += 29
        self.assertEqual(self.used(), 20000)
        self.now += 1
        self.assertEqual(self.used(), 0)
        self.assertTrue(self.reserve().replay)

    def test_cascade_handoff(self):
        self.reserve(dispatch=True, context={"agent": "A", "session": "first"})
        retry = self.reserve(dispatch=True, context={"agent": "B", "session": "handoff"})
        self.assertTrue(retry.replay)
        self.assertEqual(self.used(), 20000)

    def test_drop_during_confirmation_rolls_back(self):
        call = self.reserve(dispatch=True)

        def drop(sql, now, context):
            sql.connection.close()

        with self.assertRaises(self.driver_error):
            self.ledger.transition(
                "alpha", call.tx, "CONFIRMED", expected=call.version, proof=self.evidence(call), on_change=drop
            )
        self.assertEqual(self.open().history("alpha")[-1]["status"], "DISPATCHED")
        self.assertEqual(self.used(), 20000)

    def test_equal_ids_different_tenants(self):
        a, b = self.reserve(), self.reserve(tenant="beta")
        self.assertNotEqual(a.tx, b.tx)
        self.assertEqual(self.used(), 20000)
        with self.assertRaises(Conflict):
            self.move(b, "CANCELLED")

    def test_stale_writes_and_ambiguous_failures(self):
        call = self.reserve(expected=0)
        with self.assertRaises(Conflict):
            self.reserve("stale", expected=0)
        self.move(call, "DISPATCHED")
        with self.assertRaises(Conflict):
            self.move(call, "DISPATCHED")
        with self.assertRaises(ValueError):
            self.ledger.transition("alpha", call.tx, "FAILED", expected=2)
        self.assertEqual(self.used(), 20000)

    def test_explicit_timeout_then_nonexecution(self):
        dispatch = self.reserve(dispatch=True)
        unknown = self.ledger.uncertain("alpha", dispatch.tx, expected=dispatch.version)
        self.assertEqual(unknown.status, "RECONCILIATION_REQUIRED")
        self.now += 3_600
        self.assertEqual(self.used(), 20000)
        self.assertTrue(self.reserve(dispatch=True).replay)
        negative = self.evidence(dispatch, outcome="not_applied")
        evidence = {**negative, "authoritative": True}
        for proof in (None, "timeout", {}, self.evidence(dispatch), {**evidence, "amount": 1},
                      negative, {**negative, "authoritative": False}, {**negative, "authoritative": 1}):
            with self.subTest(proof=proof), self.assertRaises(ValueError):
                self.move(unknown, "FAILED", proof)
            self.assertEqual(self.used(), 20000)
        self.move(unknown, "FAILED", evidence)
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.reserve("retry").status, "RESERVED")

    def test_confirmation_after_failure_is_kept_for_the_operator(self):
        call = self.reserve(dispatch=True)
        failed = {**self.evidence(call, outcome="not_applied"), "authoritative": True}
        self.move(call, "FAILED", failed)
        for proof in (None, failed, {**self.evidence(call), "amount": 1}):
            with self.subTest(proof=proof), self.assertRaises(Conflict):
                self.move(call, "CONFIRMED", proof)
        self.assertEqual(self.ledger.conflicts("alpha"), [])
        self.now += 5
        for settle in (
            lambda: self.move(call, "CONFIRMED", self.evidence(call)),
            lambda: self.ledger.uncertain("alpha", call.tx, expected=call.version, proof=self.evidence(call)),
        ):
            with self.assertRaisesRegex(Conflict, "after a recorded failure"):
                settle()
        self.ledger = self.open()
        (row,) = self.ledger.conflicts("alpha")
        self.assertEqual((row["tx"], row["amount"], row["reference"], row["recorded"]),
                         (call.tx, 20000, "provider-123", self.now))
        self.assertEqual(self.ledger.conflicts("beta"), [])
        self.assertEqual([(e["tx"], e["status"], e["reason"]) for e in self.ledger.history("alpha")][-2:],
                         [(call.tx, "FAILED", ""), (call.tx, "CONFLICT", "confirmed_after_failed")])
        with self.assertRaises(Conflict):
            self.move(call, "CONFIRMED", {**self.evidence(call), "reference": "provider-456"})
        self.assertEqual(len(self.ledger.conflicts("alpha")), 2)
        self.assertEqual(self.reserve(dispatch=True).status, "FAILED")
        self.assertEqual(self.used(), 0)

    def test_clock_regression_and_budget_migration_refused(self):
        self.reserve(ttl=1)
        self.now -= 1
        with self.assertRaises(Conflict):
            self.reserve("early")
        self.now += 1
        with self.assertRaises(Conflict):
            self.ledger.reserve("alpha", "later", Budget("customer-1", "count", 25000), 1, {})
        self.assertEqual(self.used(), 20000)

    def test_stale_dispatch_commit_and_expiry_race(self):
        held = self.reserve()
        with self.assertRaises(Conflict):
            self.move(held, "EXPIRED")
        self.move(held, "CANCELLED")
        with self.assertRaises(Conflict):
            self.move(held, "DISPATCHED")
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.reserve().status, "CANCELLED")

    def test_drop_during_reservation_does_not_consume_quota(self):
        def drop(sql, tx):
            sql.connection.close()

        with self.assertRaises(self.driver_error):
            self.reserve(on_reserved=drop, dispatch=True)
        self.assertEqual(self.open().history("alpha"), [])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.reserve().status, "RESERVED")

    def test_live_process_crash_after_reserved(self):
        child = multiprocessing.get_context("spawn").Process(target=crash_after_commit, args=(self.crash_target,))
        child.start()
        child.join(timeout=20)
        if child.is_alive():
            child.terminate()
            child.join()
            self.fail("crash worker hung")
        self.assertEqual(child.exitcode, 79)
        self.observed["abrupt_process_exit"] = child.exitcode
        self.ledger = self.open()
        self.assertEqual(self.used(), 20000)
        self.observed["held_after_restart"] = self.used()
        self.assertTrue(self.reserve("crash").replay)
        self.assertEqual(self.reserve("other").status, "DENIED")
        self.now = 103
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.reserve("crash").status, "EXPIRED")
        self.observed["held_at_ttl"] = self.used()
        self.assertEqual(self.reserve("new").status, "RESERVED")

    def test_generated_traces_match_reference(self):
        rng = random.Random(1344)
        live = {}
        for i in range(70):
            if live and rng.choice([False, True]):
                tx = rng.choice(list(live))
                call, _ = live.pop(tx)
                self.move(call, "CANCELLED")
            else:
                amount = rng.randrange(1, 20000)
                permitted = sum(n for _, n in live.values()) + amount <= self.budget.ceiling
                d = self.reserve(str(i), amount)
                self.assertEqual(d.status == "RESERVED", permitted)
                if permitted:
                    live[d.tx] = (d, amount)
            self.assertEqual(self.used(), sum(n for _, n in live.values()))


class SQLiteContract(LedgerContract, unittest.TestCase):
    driver_error = sqlite3.Error

    def test_wal_and_pinned_file(self):
        with self.ledger.db.transaction() as sql:
            self.assertEqual(sql.one("PRAGMA journal_mode")[0], "wal")
            self.assertEqual(sql.one("PRAGMA synchronous")[0], 2)
        self.reserve()
        self.target.rename(self.target.with_suffix(".offline"))
        with self.assertRaises((Conflict, OSError)):
            self.reserve("other")
        self.assertFalse(self.target.exists())

    def test_workers_starting_together_share_a_new_file(self):
        context = multiprocessing.get_context("spawn")
        gate = context.Barrier(6)
        workers = [context.Process(target=open_together, args=(self.temp.name, gate, 8)) for _ in range(6)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
        self.assertEqual([worker.exitcode for worker in workers], [0] * 6)

    def test_disconnected_rejects_a_replacement_database(self):
        from graft.gateway import disconnected
        from tests.firewall_support import Fixture

        fx = Fixture(self.target)
        fx.provision()
        self.target.rename(self.target.with_suffix(".offline"))
        replacement = Fixture(self.target)
        replacement.provision(cash=3000)
        for mode in ("replay", "simulate"):
            with self.subTest(mode=mode), self.assertRaisesRegex(Conflict, "database identity"):
                with disconnected(fx.auth, fx.policy, mode):
                    self.fail("disconnected gateway opened a different database")

    def test_online_backup_preserves_uncertain_exposure(self):
        call = self.reserve(dispatch=True)
        self.ledger.uncertain("alpha", call.tx, expected=call.version)
        snapshot = self.target.with_suffix(".snapshot")
        source, copy = sqlite3.connect(self.target), sqlite3.connect(snapshot)
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
        self.target = snapshot
        self.ledger = self.open()
        self.assertEqual(self.used(), 20000)
        same = self.reserve(dispatch=True)
        self.assertEqual((same.tx, same.status, same.replay), (call.tx, "RECONCILIATION_REQUIRED", True))
        self.assertEqual(self.reserve("another").status, "DENIED")
