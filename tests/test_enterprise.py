"""Small synthetic contracts for authenticated custody, recovery and policy semantics."""

import copy
import importlib.util
import tempfile
import unittest
from pathlib import Path

from graft import evidence, policy
from graft.bridge import rpc
from graft.cascade import Meter, Signals, route
from graft.gateway import Gateway, disconnected, tool_call
from graft.guard import canonical
from graft.identity import Request, sign_request
from graft.ledger import Conflict, Ledger
from graft.showcase import PACKS, FictionalService, isolated, run_case


class Compiler(unittest.TestCase):
    def setUp(self):
        self.spec = PACKS["billing"].spec("billing")
        self.compiled = policy.compile_policy(self.spec)

    def test_strict_language(self):
        for value in (True, 1.0, -1, 0, "35"):
            with self.assertRaises(ValueError):
                policy.compile_policy(dict(self.spec, limit=value))
        for raw in ('{"limit":1,"limit":2}', '{"amount":1.5}', "NaN"):
            with self.assertRaises(ValueError):
                policy.strict_json(raw)
        for override in ({"unit": "US dollars"}, {"format": "graft-policy/2"}, {"typo": 0}):
            with self.assertRaises(ValueError):
                policy.compile_policy({**self.spec, **override})

    def test_policy_migration(self):
        upgrade = policy.migrate(self.spec, {"window_seconds": 30})
        self.assertTrue(upgrade["diff"]["migration_required"])
        self.assertEqual(self.spec["version"], 1)
        result = policy.analyze(upgrade["candidate"], reference=self.spec)
        self.assertEqual(result["checks"][0]["delay_seconds"], 30)
        self.assertEqual(result["checks"][0]["excess"], 1)

    def test_mutated_guards(self):
        self.assertEqual(policy.counterexample(self.compiled, "refund")["result"], "unsat")
        for mutation in ("race", "early_expiry", "session_reset", "per_call"):
            found = policy.counterexample(self.compiled, "refund", mutant=mutation)
            self.assertEqual(found["amounts"], [5001, 20000])
            if importlib.util.find_spec("z3"):
                other = policy.counterexample(self.compiled, "refund", mutant=mutation, solver="z3")
                self.assertEqual(other["amounts"], found["amounts"])

    def test_envelopes(self):
        args = {"resource": "r", "amount": 100, "unit": "USD.cent"}
        for msg in (
            {"type": "function", "function": {"name": "refund", "arguments": canonical(args)}},
            {"type": "tool_use", "name": "refund", "input": args},
            {"tool": "refund", "arguments": args},
        ):
            self.assertEqual(tool_call(msg), ("refund", args))
        with self.assertRaises(ValueError):
            tool_call({"tool": "refund", "arguments": dict(args, admin=True)})


class CostRouting(unittest.TestCase):
    def test_retry_accounting_and_freeze(self):
        with tempfile.TemporaryDirectory() as tmp:
            meter = Meter(Ledger(Path(tmp) / "cost.db"), "acme", 100, 80)
            meter.reserve("one", "first", "a", 60)
            with self.assertRaises(Conflict):
                meter.reserve("one", "too-big", "a", 21)
            meter.settle("first", 10, outcome="failed")
            meter.reserve("one", "retry", "a", 70, retry_of="first")
            with self.assertRaises(Conflict):
                meter.reserve("two", "too-big", "b", 21)
            result = meter.settle("retry", None)
            self.assertEqual(result["tenant"]["held"], 70)
            with self.assertRaises(Conflict):
                meter.reserve("two", "another", "b", 1)

    def test_uncertainty_precedes_cost(self):
        costs = dict(primary=3, secondary=10)
        for mode in ("adaptive", "entitlement", "fixed", "strong", "cheap", "remediate"):
            self.assertEqual(route(mode, Signals(uncertain=True), 20, costs), "reconcile")
        self.assertEqual(route("adaptive", Signals(outstanding=True), 5, costs), "review")
        self.assertEqual(route("adaptive", Signals(invalid=True), 5, costs), "remediate")


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
class Enterprise(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        pack = PACKS["billing"]
        self.service = FictionalService(self.root / "demo.db", pack.spec("billing"))
        self.service.add("r", "owner", pack.facts, {pack.effect: pack.amount})
        self.gateway = self.service.gateway

    def msg(self, key="key", gateway=None):
        return self.service.message("agent", key, "r", "refund", 20000, gateway=gateway or self.gateway)

    def call(self, msg, gateway=None):
        meta = msg["params"]["_meta"]["graft"]
        return (gateway or self.gateway).call(Request(**meta["auth"]), meta["key"], msg)

    def test_execution_replay_and_new_id(self):
        msg = self.msg()
        self.assertEqual(self.call(msg)["status"], "CONFIRMED")
        with self.assertRaises(PermissionError):
            self.call(msg)
        self.assertTrue(self.call(self.msg())["replay"])
        self.assertEqual(self.call(self.msg("other"))["reason"], "entitlement_unavailable")
        self.assertEqual(len(self.service.provider_log), 1)
        self.assertEqual(self.service.review("r", "close")["status"], "BLOCKED")
        self.service.review("r", "verified", "cash_refund", "provider evidence")
        self.assertEqual(self.service.review("r", "close")["status"], "closed")

    def test_lost_reply_and_reconciliation(self):
        def dropped(*args):
            self.service.provider(*args)
            raise TimeoutError

        self.gateway.provider = dropped
        result = self.call(self.msg())
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        self.assertIn("UNKNOWN", [item["body"]["status"] for item in self.service.evidence()["receipts"]])
        self.assertFalse(self.service.evidence()["valid"])
        self.assertTrue(self.service.review("r", "close")["pending"])
        tx = result["tx"]
        req = self.service.auth_for("reviewer", "reconcile", {"tx": tx})
        final = self.gateway.reconcile(req, tx, lambda t, x: self.service.provider_log[t, x])
        self.assertEqual(final["status"], "CONFIRMED")
        self.assertTrue(self.service.evidence()["valid"])
        self.assertEqual(len(self.service.provider_log), 1)

    def test_scope_and_expiry(self):
        msg = self.msg()
        meta = msg["params"]["_meta"]["graft"]
        proposal = self.gateway.intent(meta["key"], msg)
        with self.assertRaises(PermissionError):
            self.gateway.call(self.service.auth_for("auditor", "execute/refund", proposal), meta["key"], msg)
        wrong = sign_request(
            self.service.keys["agent"][1], "agent", "a" * 16, self.service.now, "other", "execute/refund", proposal
        )
        with self.assertRaises(PermissionError):
            self.gateway.call(wrong, meta["key"], msg)
        self.service.now += 4000
        with self.assertRaises(PermissionError):
            self.call(self.msg())
        self.assertFalse(self.service.provider_log)

    def test_revocation_and_rotation(self):
        self.service.auth.rotate("agent", "new", b"x" * 32)
        with self.assertRaises(PermissionError):
            self.call(self.msg())
        proposal = self.gateway.intent("key", self.msg())
        auth = sign_request(b"x" * 32, "new", "n" * 16, self.service.now, "store", "execute/refund", proposal)
        self.assertEqual(self.gateway.call(auth, "key", self.msg())["status"], "CONFIRMED")

    def test_approval_is_bound_to_intent(self):
        self.gateway = Gateway(self.service.auth, self.service.policy, self.service.provider, mode="approval-required")
        self.assertEqual(self.call(self.msg())["reason"], "approval_required")
        approved = self.service.message("agent", "new", "r", "refund", 20000, approve=True, gateway=self.gateway)
        with self.assertRaises(PermissionError):
            self.call(approved, self.service.gateway)
        self.assertEqual(self.call(approved)["status"], "CONFIRMED")

    def test_malformed_and_forged_principal(self):
        msg = self.msg()
        msg["params"]["arguments"]["amount"] = 1
        self.assertIn("error", rpc(self.gateway, msg))
        msg["params"]["arguments"]["tenant"] = "other"
        self.assertIn("error", rpc(self.gateway, msg))
        self.assertFalse(self.service.provider_log)

    def test_shadow_and_replay_cannot_forward(self):
        for mode in ("shadow", "replay"):
            with self.assertRaises(ValueError):
                Gateway(self.service.auth, self.service.policy, self.service.provider, mode=mode)
        shadow = Gateway(self.service.auth, self.service.policy, mode="shadow")
        self.assertEqual(self.call(self.msg(gateway=shadow), shadow)["status"], "WOULD_ALLOW")
        with disconnected(self.service.auth, self.service.policy, "replay") as replay:
            self.assertEqual(self.call(self.msg(gateway=replay), replay)["status"], "WOULD_ALLOW")
        self.assertFalse(self.service.provider_log)
        self.assertEqual(self.service.ledger.history("acme"), [])

    def test_chain_boundaries(self):
        self.call(self.msg())
        items = self.service.evidence()["receipts"]
        signer = self.service.signer
        keys = evidence.Trust.pair(signer.public, signer.execution_public)
        self.assertTrue(evidence.verify_chain(items, keys, "acme"))
        self.assertFalse(evidence.verify_chain(items, keys, "other"))
        self.assertFalse(evidence.verify_chain(items, keys, "acme", root="0" * 64))
        self.assertFalse(evidence.verify_chain(items, keys, "acme", upstream="1" * 64))
        swapped = evidence.Trust.pair(signer.execution_public, signer.public)
        self.assertFalse(evidence.verify_chain(items, swapped, "acme"))
        for attack in (items[::-1], items[:-1], items * 2, items[1:]):
            self.assertFalse(evidence.verify_chain(attack, keys, "acme"))
        altered = copy.deepcopy(items)
        altered[1]["body"]["policy_version"] += 1
        self.assertFalse(evidence.verify_chain(altered, keys, "acme"))
        with self.assertRaises(ValueError):
            evidence.decode(canonical(items) + b"\n")

    def test_synthetic_packs(self):
        for name in PACKS:
            with self.subTest(pack=name):
                result = run_case(self.root / (name + ".db"), name)
                self.assertEqual([x["status"] for x in result["transactions"]], ["DENIED", "CONFIRMED", "DENIED"])
                self.assertTrue(result["evidence"]["valid"])
                self.assertEqual(result["obligations"][1]["after"]["status"], "closed")

    def test_isolated_recovery_demonstrations(self):
        race = isolated("billing", scenario="race")
        self.assertCountEqual([row["status"] for row in race["experiment"]["outcomes"]], ["CONFIRMED", "DENIED"])
        self.assertEqual(race["provider_records"], 1)
        self.assertEqual(race["exposure"]["used"], 20000)
        self.assertTrue(race["evidence"]["valid"])
        lost = isolated("payments", scenario="lost-reply")
        self.assertEqual(lost["experiment"]["first"]["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(lost["experiment"]["attempted_close"]["status"], "BLOCKED")
        self.assertTrue(lost["experiment"]["retry"]["replay"])
        self.assertEqual(lost["experiment"]["lookup"]["status"], "CONFIRMED")
        self.assertEqual(lost["experiment"]["closure"]["status"], "closed")
        self.assertEqual(lost["provider_records"], 1)
        self.assertTrue(lost["evidence"]["valid"])

    def test_scoped_account_and_upstream_are_bound(self):
        pack = PACKS["billing"]
        service = FictionalService(self.root / "upstream.db", pack.spec("billing"), upstream="1" * 64)
        with self.assertRaises(PermissionError):
            service.add("r", "outside", pack.facts, {pack.effect: pack.amount})
        service.add("r", "owner", pack.facts, {pack.effect: pack.amount})
        msg = service.message("agent", "k", "r", "refund", 20000)
        other = Gateway(service.auth, service.policy, service.provider, mode="enforce+receipt", upstream="2" * 64)
        with self.assertRaises(PermissionError):
            self.call(msg, other)
        self.assertEqual(self.call(msg, service.gateway)["status"], "CONFIRMED")
        self.assertTrue(service.evidence()["valid"])
        for item in service.evidence()["receipts"]:
            self.assertEqual(item["body"]["upstream_read_receipt_sha256"], "1" * 64)
