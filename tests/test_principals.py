"""Independent principals, approval provenance and account isolation. No network required."""

import copy
import importlib.util
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from graft import signing
from graft.gateway import Gateway, UnknownOutcome, disconnected, tool_call
from graft.identity import Authority, PolicyGrant, sign_request
from graft.ledger import IN_FLIGHT_SECONDS, Conflict
from graft.policy import compile_policy
from tests.firewall_support import Fixture


class IdentityTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.fx = Fixture(Path(work.name) / "firewall.sqlite")
        self.fx.provision()
        self.gw = self.fx.gateway

    def test_registered_accounts_and_tenants(self):
        self.fx.provision(resource="private", account="private")
        for request in (
            self.fx.request(resource="private"), self.fx.request(kid="other"), self.fx.request(kid="auditor"),
        ):
            with self.assertRaises(PermissionError):
                self.gw.call(*request)
        with self.assertRaises(PermissionError):
            self.fx.review(resource="private")
        self.assertFalse(self.fx.log)

    def test_invalid_claims_are_data(self):
        for name in ("tenant", "owner", "human", "agent", "service", "role", "policy", "approver", "auth"):
            req, key, message = self.fx.request()
            message["arguments"][name] = "administrator"
            with self.assertRaises(ValueError):
                self.gw.call(req, key, message)
            with self.assertRaises(ValueError):
                tool_call({**self.fx.message(), name: "administrator"})
        with self.assertRaises(ValueError):
            tool_call({"type": "function", "function": {"name": "refund", "arguments": '{"amount":1,"amount":2}'}})
        self.assertFalse(self.fx.log)

    def test_untrusted_amount_key_audience_and_signature(self):
        req, key, message = self.fx.request()
        stranger = sign_request(self.fx.credentials["agent"][1], "agent", req.nonce, req.timestamp, "different",
                                "execute/refund", self.gw.intent(key, message))
        for attempt in ((req, "other", message), (req, key, self.fx.message(amount=1)),
                        (stranger, key, message), (replace(req, signature="0" * 64), key, message)):
            with self.assertRaises(PermissionError):
                self.gw.call(*attempt)
        self.assertFalse(self.fx.log)

    def test_signing_context_cannot_change(self):
        shadow = self.fx.install("shadow")
        linked = self.fx.install("enforce", "2" * 64)
        with self.assertRaises(PermissionError):
            self.gw.call(*self.fx.request(gateway=shadow))
        with self.assertRaises(PermissionError):
            self.gw.call(*self.fx.request(gateway=linked))
        with self.assertRaises(PermissionError):
            linked.call(*self.fx.request())
        self.assertFalse(self.fx.log)

    def test_approval_scope_subject_and_revocation(self):
        self.fx.gateway = self.fx.install("approval-required")
        gw = self.fx.gateway
        with self.assertRaises(PermissionError):
            self.fx.approve(kid="self")
        with self.assertRaises(PermissionError):
            self.fx.approve(kid="agent")
        with self.assertRaises(PermissionError):
            self.fx.approve(executor="other")
        self.fx.approve()
        self.assertEqual(gw.call(*self.fx.request(kid="next"))["reason"], "approval_required")
        self.fx.approve("revoke")
        self.fx.auth.revoke("supervisor")
        self.assertEqual(gw.call(*self.fx.request("revoke"))["reason"], "approval_required")
        self.assertFalse(self.fx.log)

    def test_approval_time_and_exact_key(self):
        self.fx.gateway = self.fx.install("approval-required")
        self.fx.approve(ttl=1)
        self.fx.now += 1
        self.assertEqual(self.fx.gateway.call(*self.fx.request())["reason"], "approval_required")
        self.fx.approve("yes")
        self.assertEqual(self.fx.gateway.call(*self.fx.request("wrong"))["reason"], "approval_required")
        self.assertEqual(self.fx.gateway.call(*self.fx.request("yes"))["status"], "CONFIRMED")
        self.assertEqual(len(self.fx.log), 1)

    def test_distinct_identities_and_credentials(self):
        p, secret = self.fx.credentials["agent"]
        for changes in ({"agent": p.human}, {"tenant": p.service}, {"scopes": frozenset({"approve", "execute/x"})},
                        {"scopes": frozenset({"*"}), "accounts": frozenset()}):
            with self.assertRaises(ValueError):
                replace(p, **changes)
        with self.assertRaises(ValueError):
            Authority(self.fx.ledger, "desk", {"a": (p, secret), "b": (p, secret)}, grants=self.fx.grants)
        with self.assertRaises(ValueError):
            Authority(self.fx.ledger, "desk", {"a": (replace(p, agent="publisher"), secret)}, grants=self.fx.grants)

    def test_expired_request_and_revocation_across_workers(self):
        stale = self.fx.request()
        self.fx.now += 61
        with self.assertRaises(PermissionError):
            self.gw.call(*stale)
        worker = Authority(self.fx.ledger, "desk", self.fx.credentials, grants=self.fx.grants)
        worker.rotate("agent", "replacement", bytes(range(32)))
        with self.assertRaises(PermissionError):
            self.gw.call(*self.fx.request())
        self.assertFalse(self.fx.log)

    def test_nonce_and_rate_are_atomic(self):
        signed = self.fx.request()

        def run(_):
            try:
                return self.gw.call(*signed)["status"]
            except PermissionError:
                return "BLOCKED"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(run, range(2)), ["CONFIRMED", "BLOCKED"])
        p, secret = self.fx.credentials["agent"]
        authority = Authority(self.fx.ledger, "desk", {"agent": (replace(p, per_minute=1), secret)},
                              grants=self.fx.grants)
        with self.assertRaisesRegex(PermissionError, "rate"):
            Gateway(authority, self.fx.policy, self.fx.apply).call(*self.fx.request())
        self.assertEqual(len(self.fx.log), 1)

    def test_changed_policy_and_stale_grant_fail_closed(self):
        policy = compile_policy({**self.fx.spec, "version": 2})
        changed = Gateway(self.fx.auth, policy, self.fx.apply)
        with self.assertRaises(PermissionError):
            changed.call(*self.fx.request(gateway=changed))
        expired = replace(self.fx.grants[0], expires=self.fx.now)
        source = Authority(self.fx.ledger, "desk", self.fx.credentials, grants=[expired])
        with self.assertRaises(PermissionError):
            Gateway(source, self.fx.policy, self.fx.apply).call(*self.fx.request())
        self.assertFalse(self.fx.log)

    def test_handoff_does_not_repeat_dispatch(self):
        self.gw.call(*self.fx.request())
        duplicate = self.gw.call(*self.fx.request(kid="next"))
        self.assertEqual((duplicate["status"], duplicate["replay"]), ("CONFIRMED", True))
        self.assertEqual(len(self.fx.log), 1)
        self.fx.provision("second")
        with self.assertRaises(Conflict):
            self.gw.call(*self.fx.request("key", resource="second"))

    def reconcile(self, tx, outcome, **kw):
        request = self.fx.sign("reviewer", "reconcile", {"tx": tx})
        reply = outcome and {"transaction": tx, "amount": 20000, "reference": "lookup", "outcome": outcome,
                             "authoritative": True}
        return self.gw.reconcile(request, tx, lambda *_: reply, **kw)["status"]

    def test_lookup_during_a_provider_call_cannot_release_the_claim(self):
        def slow(tenant, tx, tool, args):
            for outcome in ("not_applied", None, "not_applied"):
                with self.assertRaisesRegex(Conflict, "in flight"):
                    self.reconcile(tx, outcome)
            self.fx.now += 10
            with self.assertRaisesRegex(Conflict, "in flight"):
                self.reconcile(tx, "not_applied", min_age=11)
            self.assertEqual(self.gw.call(*self.fx.request("second"))["reason"], "reconciliation_required")
            return self.fx.apply(tenant, tx, tool, args)

        self.gw.provider = slow
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")
        self.assertEqual(len(self.fx.log), 1)
        self.assertEqual(self.fx.ledger.conflicts("a"), [])

    def test_a_timeout_does_not_let_a_lookup_release_the_claim_early(self):
        def timeout(*_):
            raise TimeoutError      # the request itself is still on its way

        self.gw.provider = timeout
        lost = self.gw.call(*self.fx.request())
        self.assertEqual(lost["status"], "RECONCILIATION_REQUIRED")
        self.fx.now += IN_FLIGHT_SECONDS - 1
        for outcome in ("not_applied", None):
            with self.assertRaisesRegex(Conflict, "in flight"):
                self.reconcile(lost["tx"], outcome)
        self.fx.now += 1
        self.assertEqual(self.reconcile(lost["tx"], "not_applied"), "FAILED")

    def test_an_early_recover_does_not_make_a_request_older(self):
        def slow(tenant, tx, tool, args):
            self.fx.now += 5
            self.fx.ledger.recover("a", after=1)
            raise TimeoutError

        self.gw.provider = slow
        with self.assertRaises(UnknownOutcome) as raised:
            self.gw.call(*self.fx.request())
        with self.assertRaisesRegex(Conflict, "in flight"):
            self.reconcile(raised.exception.tx, "not_applied")
        self.assertEqual(self.reconcile(raised.exception.tx, "confirmed"), "CONFIRMED")

    def test_confirmed_lookup_settles_a_young_dispatch(self):
        def slow(tenant, tx, tool, args):
            self.assertEqual(self.reconcile(tx, "confirmed"), "CONFIRMED")
            return self.fx.apply(tenant, tx, tool, args)

        self.gw.provider = slow
        with self.assertRaises(UnknownOutcome):
            self.gw.call(*self.fx.request())
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")
        self.assertEqual(self.fx.ledger.conflicts("a"), [])

    def test_provider_that_outlives_the_age_limit_leaves_a_conflict(self):
        def very_slow(tenant, tx, tool, args):
            self.fx.now += IN_FLIGHT_SECONDS
            self.assertEqual(self.reconcile(tx, "not_applied"), "FAILED")
            return self.fx.apply(tenant, tx, tool, args)

        self.gw.provider = very_slow
        with self.assertRaises(UnknownOutcome) as raised:
            self.gw.call(*self.fx.request())
        (row,) = self.fx.ledger.conflicts("a")
        self.assertEqual((row["tx"], row["amount"]), (raised.exception.tx, 20000))
        self.assertEqual(self.fx.ledger.history("a")[-1]["status"], "CONFLICT")

    def test_offline_operations_cannot_settle_on_live_ledger(self):
        for mode, status in (("replay", "WOULD_ALLOW"), ("simulate", "SIMULATED")):
            with self.assertRaises(ValueError):
                Gateway(self.fx.auth, self.fx.policy, self.fx.apply, mode=mode)
            with disconnected(self.fx.auth, self.fx.policy, mode) as preview:
                response = preview.call(*self.fx.request(gateway=preview))
                self.assertEqual(response["status"], status)
                self.assertFalse(response["dispatched"])
        self.assertFalse(self.fx.ledger.history("a"))
        self.assertFalse(self.fx.log)
        self.assertEqual(self.gw.call(*self.fx.request())["status"], "CONFIRMED")

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_independent_policy_signature(self):
        signer = signing._crypto()[0].Ed25519PrivateKey.generate()
        payload = self.fx.grants[0].signed(signer)
        trusted = {"publisher": signer.public_key().public_bytes_raw()}
        self.assertEqual(PolicyGrant.verify(payload, trusted), self.fx.grants[0])
        for name, value in (("tenant", "b"), ("version", 2), ("policy_sha256", "0" * 64)):
            wrong = copy.deepcopy(payload)
            wrong["grant"][name] = value
            with self.assertRaises(PermissionError):
                PolicyGrant.verify(wrong, trusted)
        with self.assertRaises(PermissionError):
            PolicyGrant.verify(payload, {})
