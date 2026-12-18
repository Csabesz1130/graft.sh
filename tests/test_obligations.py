"""Business outcomes and cost holds. The same cases can run against a disposable PostgreSQL schema."""

from __future__ import annotations

import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from graft.cascade import Meter, Signals, route, run_turn
from graft.gateway import Gateway
from graft.guard import canonical, digest
from graft.identity import Authority
from graft.ledger import Conflict
from tests.firewall_support import Fixture


class WorkflowTests(unittest.TestCase):
    def database(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        return Path(work.name) / "cases.db"

    def setUp(self):
        self.fx = Fixture(self.database())
        self.gw = self.fx.gateway
        self.meter = Meter(self.fx.ledger, "a", 2200000, 2000000)

    def test_owed_refund_cannot_silently_close(self):
        self.fx.provision()
        self.assertEqual(self.fx.review("close")["unresolved"], ["cash"])
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")
        self.assertEqual(self.fx.review("close")["status"], "BLOCKED")
        self.assertEqual(self.gw.call(*self.fx.request("other"))["reason"], "entitlement_unavailable")
        self.fx.review("verified", obligation="cash", reason="provider lookup confirmed")
        self.assertEqual(self.fx.review("close")["status"], "closed")
        with self.assertRaises(Conflict):
            self.fx.review("eligible", obligation="cash", reason="again")
        summary = self.fx.review()["record"]
        self.assertNotIn(b"provider lookup confirmed", canonical(summary))
        events = summary["obligations"]["cash"]["history"]
        self.assertEqual([e["to"] for e in events], ["eligible", "claimed", "executed", "verified"])
        for previous, current in zip(events[:-1], events[1:], strict=True):
            self.assertEqual(current["previous"], digest(previous))
        self.assertEqual(len(self.fx.log), 1)

    def test_omitted_obligation_is_unassessed(self):
        self.fx.provision(obligations={})
        self.assertEqual(self.fx.review()["record"]["obligations"]["cash"]["state"], "unassessed")
        self.assertEqual(self.fx.review("close")["status"], "BLOCKED")
        with self.assertRaises(Conflict):
            self.fx.review("verified", obligation="cash", reason="invented")
        data = {"resource": "r", "obligation": "cash", "amount": 20000, "reason": "invoice audit"}
        request = self.fx.sign("admin", "admin", {**data, "policy": self.fx.policy.sha256})
        self.gw.assess(request, **data)
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")

    def test_zero_refund_requires_waiver(self):
        self.fx.provision(cash=0)
        self.assertEqual(self.fx.review("close")["status"], "BLOCKED")
        with self.assertRaises(ValueError):
            self.fx.review("waived", obligation="cash")
        self.fx.review("waived", obligation="cash", reason="independent zero balance")
        self.assertEqual(self.fx.review("close")["status"], "closed")
        self.assertFalse(self.fx.log)

    def test_duplicate_invoice_under_another_case_id(self):
        def provision(resource):
            data = {
                "resource": resource, "account": "owner", "created": self.fx.now, "state": "open",
                "facts": {"paid": True}, "obligations": {"cash": 20000}, "entitlement_ids": {"cash": "invoice-1"},
            }
            req = self.fx.sign("admin", "admin", {**data, "policy": self.fx.policy.sha256})
            self.gw.provision(req, **data)

        provision("original")
        with self.assertRaises(Conflict):
            provision("renamed")

    def test_unknown_blocks_review_and_automatic_escalation(self):
        self.fx.provision()

        def timeout(*args):
            self.fx.apply(*args)
            raise TimeoutError

        self.gw.provider = timeout
        result = self.gw.call(*self.fx.request())
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        self.fx.now += 90
        review = self.fx.review()
        self.assertEqual(review["record"]["obligations"]["cash"]["state"], "uncertain")
        self.assertEqual(self.fx.review("close")["pending"], 1)
        self.assertEqual(self.gw.call(*self.fx.request("b", "next"))["reason"], "reconciliation_required")
        for action in ("verified", "eligible", "waived", "attest"):
            with self.assertRaises(Conflict):
                self.fx.review(action, obligation="cash", reason="untrusted guess")
        for strategy in ("fixed", "entitlement", "cheap", "strong", "adaptive", "remediate"):
            self.assertEqual(route(strategy, Signals.from_review(review), 100, {}), "reconcile")
        tx = result["tx"]
        req = self.fx.sign("reviewer", "reconcile", {"tx": tx})
        settled = self.gw.reconcile(req, tx, lambda t, key: self.fx.log[0])
        self.assertEqual(settled["status"], "CONFIRMED")
        self.assertEqual(self.fx.review()["record"]["obligations"]["cash"]["state"], "executed")
        self.assertEqual(len(self.fx.log), 1)

    def test_executing_human_cannot_verify_their_own_claim(self):
        self.fx.provision()
        self.gw.call(*self.fx.request())
        identity = replace(self.fx.credentials["reviewer"][0], human="user")
        registry = {**self.fx.credentials, "reviewer": (identity, secrets.token_bytes(32))}
        auth = Authority(self.fx.ledger, "desk", registry, grants=self.fx.grants)
        self.fx.credentials = registry
        self.fx.gateway = Gateway(auth, self.fx.policy)
        with self.assertRaises(PermissionError):
            self.fx.review("verified", obligation="cash", reason="self audit")

    def test_independent_external_dependencies(self):
        self.fx.provision(obligations={"cash": 20000, "external_check": 1})
        with self.assertRaises(Conflict):
            self.fx.review("attest", obligation="cash", reason="skip the ledger")
        self.fx.review("attest", obligation="external_check", reason="independent evidence")
        self.assertEqual(self.fx.review()["unresolved"], ["cash"])

    def test_closed_when_deferred_is_refused(self):
        self.fx.provision()
        for state in ("offered", "deferred", "escalated", "eligible", "unresolved", "eligible"):
            self.fx.review(state, obligation="cash", reason="reviewed")
            self.assertEqual(self.fx.review("close")["status"], "BLOCKED")
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")

    def test_authoritative_negative_allows_fresh_attempt(self):
        self.fx.provision()
        self.gw.provider = lambda tenant, tx, tool, args: {
            "transaction": tx, "amount": args["amount"], "reference": "record",
            "outcome": "not_applied", "authoritative": True,
        }
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "FAILED")
        self.assertEqual(self.fx.review()["record"]["obligations"]["cash"]["state"], "eligible")
        self.gw.provider = self.fx.apply
        self.assertEqual(self.gw.call(*self.fx.request("second", "next"))["status"], "CONFIRMED")

    def test_concurrent_compensation_across_handoffs(self):
        self.fx.provision(cash=5000)
        calls = [self.fx.request(k, k, amount=5000) for k in ("agent", "next")]
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda p: self.gw.call(*p)["status"], calls))
        self.assertCountEqual(outcomes, ["CONFIRMED", "DENIED"])
        self.assertEqual(len(self.fx.log), 1)

    def test_cost_reservations_race_and_failed_retry_charge(self):
        def reserve(session):
            try:
                self.meter.reserve(session, session, "primary", 1200000)
            except Conflict:
                return None
            return session

        with ThreadPoolExecutor(2) as pool:
            sessions = list(pool.map(reserve, ("A", "B")))
        winner, = [s for s in sessions if s]
        self.meter.settle(winner, 300000, outcome="failed")
        self.meter.reserve(winner, "retry", "secondary", 1000000, retry_of=winner)
        with self.assertRaises(Conflict):
            self.meter.reserve(winner, "again", "primary", 1, retry_of=winner)
        self.meter.settle("retry", 900000)
        self.assertEqual(self.meter.balance(winner)["tenant"]["spent"], 1200000)
        with self.assertRaises(Conflict):
            self.meter.reserve("different", "over", "primary", 1000001)

    def test_ambiguous_charge_freezes_and_reconciles(self):
        key = self.meter.reserve("A", "x", "primary", 1000000)
        self.meter.reserve("B", "y", "primary", 900000)
        self.meter.settle("x", None)
        with self.assertRaises(Conflict):
            self.meter.reserve("other", "retry", "primary", 1)
        self.meter.settle("y", 700000)
        self.assertEqual(self.meter.balance("A")["tenant"]["held"], 1000000)
        proof = {"idempotency_key": key, "reference": "record", "outcome": "failed",
                 "authoritative": True, "cost_microdollars": 480000}
        with self.assertRaises(Conflict):
            self.meter.reconcile("x", lambda k: {**proof, "cost_microdollars": 1000001})
        with self.assertRaises(Conflict):
            self.meter.reconcile("x", lambda k: {**proof, "idempotency_key": "wrong"})
        accounts = self.meter.reconcile("x", lambda k: proof)
        self.assertEqual(accounts["tenant"]["spent"], 1180000)
        self.assertFalse(accounts["tenant"]["frozen"])
        with self.assertRaises(Conflict):
            self.meter.reconcile("x", lambda k: proof)

    def test_abandoned_and_overquoted_attempts_keep_full_hold(self):
        self.meter.reserve("A", "old", "primary", 300000)
        self.meter.reserve("A", "over", "secondary", 200000)
        with self.assertRaises(Conflict):
            self.meter.abandon("old")
        self.fx.now += 61
        self.meter.abandon("old")
        self.meter.settle("over", 200001)
        state = self.meter.balance("A")["tenant"]
        self.assertEqual((state["held"], state["uncertain"], state["frozen"]), (500000, 2, True))

    def test_cascade_uses_maximum_and_never_resends_on_timeout(self):
        sent = []

        def timeout(**kw):
            sent.append(kw["max_microdollars"])
            raise TimeoutError

        def invoke(attempt):
            return run_turn(self.meter, "A", attempt, "adaptive", Signals(outstanding=True),
                            {"secondary": timeout}, {"primary": 100000, "secondary": 600000})

        self.assertEqual(invoke("first")["outcome"], "unknown")
        self.assertFalse(invoke("second")["dispatched"])
        self.assertEqual(sent, [600000])
        self.assertEqual(self.meter.balance("A")["tenant"]["held"], 600000)
