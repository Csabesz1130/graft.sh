"""Authenticated IFC decisions in the same SQL transaction as quota and obligation claims."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from graft import bridge, evidence, signing
from graft.gateway import Gateway, disconnected
from graft.guard import canonical
from graft.ifc import Sink, WebAuthn, sign_step_up
from graft.ifc.receipt import decode, encode
from graft.ifc.synthetic import issue
from graft.ledger import Conflict, Ledger
from tests.firewall_support import Fixture

MAIL = {"tenant": "a", "integrity": "UNTRUSTED_EXTERNAL", "sensitivity": "PUBLIC", "source": "mail", "at": -10}
TICKET = {"tenant": "a", "integrity": "TRUSTED", "sensitivity": "INTERNAL", "source": "ticket", "at": -1}


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the IFC extra")
class NonInterference(unittest.TestCase):
    def database(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        return Path(work.name) / "firewall.sqlite"

    def setUp(self):
        self.path = self.database()
        self.signer = evidence.Signer.ephemeral()
        self.fx = Fixture(self.path, signer=self.signer)
        self.fx.provision(cash=18000)
        self.generate = signing._crypto()[0].Ed25519PrivateKey.generate
        self.user = self.generate()
        self.kw = {
            "tenant": "a", "human": "user", "session": "read-001", "sinks": {"refund": Sink("money_out")},
            "user_key": self.user, "now": self.fx.now, "reader_key": self.generate(), "label_key": self.generate(),
        }
        self.args = self.fx.message(amount=18000)["arguments"]

    def bind(self, reads=None, **kw):
        gate, receipt, leaves, labels = issue(reads or [MAIL], **{**self.kw, **kw})
        return gate.bind(receipt, leaves, labels=labels)

    def signed(self, bound, key, *, signer=None, **changes):
        fields = {
            "tenant": "a", "human": "user", "session": bound.gate.session, "key": key, "tool": "refund",
            "policy_sha256": self.fx.policy.sha256, "arguments": self.args, "upstream": bound.upstream,
            "issued_at": self.fx.now - 2, "expires": self.fx.now + 30,
        }
        proof = sign_step_up(signer or self.user, **{**fields, **changes})
        return replace(bound, step_up=proof)

    def gateway(self, bound, mode="enforce+receipt"):
        return Gateway(self.fx.auth, self.fx.policy, self.fx.apply if mode != "shadow" else None, mode=mode, ifc=bound)

    def call(self, gateway, key="key"):
        return gateway.call(*self.fx.request(key, amount=18000, gateway=gateway))

    def preview(self, bound, **kw):
        fields = {
            "tenant": "a", "human": "user", "key": "key", "tool": "refund", "arguments": self.args,
            "policy_sha256": self.fx.policy.sha256, "consume": False,
        }
        with self.fx.ledger.atomic("a") as (sql, now):
            return bound.check(self.fx.ledger, sql, now, **{**fields, **kw})

    def test_denial_is_durable_and_step_up_consumes_one_entitlement(self):
        bound = self.bind([MAIL, TICKET])
        gw = self.gateway(bound)
        denied = self.call(gw)
        self.assertEqual((denied["status"], denied["reason"]), ("DENIED", "DENIED_TAINTED_CONTEXT"))
        self.assertFalse(self.fx.log)
        reopened = Ledger(self.path, clock=lambda: self.fx.now)
        self.assertEqual([r["status"] for r in reopened.history("a")], ["PROPOSED", "DENIED"])
        self.assertEqual(reopened.exposure("a", self.fx.policy.budget("owner").bucket), {"used": 0, "revision": 0})
        self.assertTrue(self.call(gw)["replay"])
        stepped = self.gateway(self.signed(bound, "yes"))
        self.assertEqual(self.call(stepped, "yes")["status"], "CONFIRMED")
        self.assertTrue(self.call(stepped, "yes")["replay"])
        self.assertEqual(len(self.fx.log), 1)
        chain = [r["receipt"] for r in reopened.history("a") if r["receipt"]]
        trust = evidence.Trust.pair(self.signer.public, self.signer.execution_public)
        self.assertEqual(len(chain), 2)
        self.assertTrue(evidence.verify_chain(chain, trust, "a", upstream=bound.upstream, require_confirmed=True))
        self.assertFalse(evidence.verify_chain(chain, trust, "a", upstream="f" * 64))

    def test_all_high_effects_and_policy_elevation(self):
        for effect in ("money_out", "external_egress", "account_admin", "code_merge"):
            bound = self.bind(sinks={"refund": Sink(effect)})
            self.assertEqual(self.preview(bound), "DENIED_TAINTED_CONTEXT")
            self.assertEqual(self.preview(self.signed(bound, "key")), "")
        low = self.bind(sinks={"refund": Sink("low_risk")})
        self.assertEqual(self.preview(low), "")
        self.assertEqual(self.preview(low, require_step_up=True), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.preview(low, tool="unlisted"), "DENIED_UNREGISTERED_SINK")
        self.assertEqual(self.preview(low, tenant="b"), "DENIED_IFC_SUBJECT")
        self.assertEqual(self.preview(low, human="other"), "DENIED_IFC_SUBJECT")

    def test_mandate_must_follow_all_untrusted_reads_and_bind_exact_action(self):
        bound = self.bind([MAIL, {**MAIL, "at": -4}, TICKET])
        self.assertEqual(self.preview(self.signed(bound, "key", issued_at=self.fx.now - 3)), "")
        for override in (
            {"issued_at": self.fx.now - 4}, {"issued_at": self.fx.now - 5},
            {"expires": self.fx.now}, {"issued_at": self.fx.now + 1}, {"tenant": "b"}, {"human": "other"},
            {"session": "other"}, {"tool": "ship"}, {"policy_sha256": "0" * 64}, {"upstream": "1" * 64},
            {"arguments": {**self.args, "amount": 17999}}, {"arguments": {**self.args, "resource": "other"}},
            {"signer": self.generate()},
        ):
            with self.subTest(fields=list(override)):
                self.assertEqual(self.preview(self.signed(bound, "key", **override)), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.preview(self.signed(bound, "rebound")), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.preview(replace(bound, step_up=b"true")), "DENIED_TAINTED_CONTEXT")

    def test_native_time_uses_conservative_bound_without_a_timing_authority(self):
        bound = self.bind()
        native = replace(bound.gate, trust=replace(bound.gate.trust, label_authority=None))
        bound = replace(bound, gate=native, labels=None)
        self.assertEqual(self.preview(self.signed(bound, "key", issued_at=self.fx.now)), "DENIED_TAINTED_CONTEXT")
        self.fx.now += 1
        self.assertEqual(self.preview(self.signed(bound, "key", issued_at=self.fx.now)), "")

    def test_only_explicit_mixed_tenant_aggregation_with_the_target_is_permitted(self):
        a, b, c = (dict(TICKET, tenant=t) for t in ("a", "b", "c"))
        for reads, aggregator, allowed in (
            ([a], False, True), ([dict(a, tenant=None)], False, True), ([b], False, False),
            ([b], True, False), ([a, b], False, False), ([a, b], True, True), ([b, c], True, False),
        ):
            bound = self.bind(reads, aggregator=aggregator)
            self.assertEqual(self.preview(bound), "" if allowed else "DENIED_CROSS_TENANT")
            self.assertEqual(self.preview(self.signed(bound, "key")), "" if allowed else "DENIED_CROSS_TENANT")
        mixed = self.bind([MAIL, b], aggregator=True)
        self.assertEqual(self.preview(mixed), "DENIED_TAINTED_CONTEXT")

    def test_egress_allowlist_is_exact_and_not_overridden_by_signature(self):
        approved = frozenset({"internal.example"})
        cases = (
            (Sink("external_egress"), False), (Sink("external_egress", "public_webhook"), False),
            (Sink("external_egress", "third_party_email"), False),
            (Sink("external_egress", "domain", "internal.example.other"), False),
            (Sink("external_egress", "domain", "sub.internal.example"), False),
            (Sink("external_egress", "domain", "internal.example"), True),
            (Sink("low_risk", "public_webhook"), False), (Sink("low_risk"), True),
        )
        for sensitivity in ("CONFIDENTIAL", "SECRET"):
            for sink, expected in cases:
                reads = [dict(TICKET, sensitivity=sensitivity)]
                bound = self.bind(reads, sinks={"refund": sink}, approved_domains=approved)
                self.assertEqual(self.preview(self.signed(bound, "key")), "" if expected else "DENIED_SECRET_EGRESS")
        for host in ("Internal.example", "*.example", "internal.example.", "internal.example:1234", "user@example"):
            with self.assertRaises(ValueError):
                Sink("external_egress", "domain", host)

    def test_dynamic_merchant_must_match_fixed_route_and_clear_the_secret_allowlist(self):
        approved = frozenset({"merchant.example", "other.example"})
        reads = [dict(TICKET, sensitivity="SECRET")]
        bound = self.bind(reads, approved_domains=approved)
        self.assertEqual(self.preview(bound, destination_domain="merchant.example"), "")
        self.assertEqual(self.preview(bound, destination_domain="outside.example"), "DENIED_SECRET_EGRESS")
        self.assertEqual(self.preview(bound, destination_domain="invalid/path"), "DENIED_UNREGISTERED_SINK")
        fixed = self.bind(
            reads, approved_domains=approved, sinks={"refund": Sink("money_out", "domain", "merchant.example")},
        )
        self.assertEqual(self.preview(fixed, destination_domain="other.example"), "DENIED_UNREGISTERED_SINK")
        self.assertEqual(self.preview(fixed, destination_domain="merchant.example"), "")
        low = self.bind(sinks={"refund": Sink("low_risk")})
        self.assertEqual(self.preview(low, destination_domain="merchant.example"), "DENIED_TAINTED_CONTEXT")

    def test_durable_policy_pin_survives_restart_and_forbids_omission_or_downgrade(self):
        bound = self.bind()
        self.gateway(bound)
        reopened = Fixture(self.path)
        self.assertEqual(self.call(self.fx.gateway)["reason"], "DENIED_MISSING_READ_RECEIPT")
        request = reopened.request("again", amount=18000)
        self.assertEqual(reopened.gateway.call(*request)["reason"], "DENIED_MISSING_READ_RECEIPT")
        for changes in (
            {"aggregator": True}, {"sinks": {"refund": Sink("low_risk")}},
            {"user_key": self.generate().public_key().public_bytes_raw()}, {"approved_domains": frozenset({"x.test"})},
            {"trust": replace(bound.gate.trust, label_authority=None)},
        ):
            with self.assertRaises(Conflict):
                self.gateway(replace(bound, gate=replace(bound.gate, **changes)))
        self.assertFalse(self.fx.log)
        self.assertFalse(reopened.log)
        fresh = self.gateway(self.bind([TICKET], session="read-002"))
        self.assertEqual(self.call(fresh, "fresh")["status"], "CONFIRMED")

    def test_stale_snapshot_and_relabelled_session_cannot_clear_taint(self):
        old = self.bind([dict(MAIL, integrity="TRUSTED")], now=self.fx.now - 1)
        old.observe(self.fx.ledger, policy_sha256=self.fx.policy.sha256)
        tainted = self.bind()
        self.assertEqual(self.call(self.gateway(tainted))["reason"], "DENIED_TAINTED_CONTEXT")
        reloaded = self.gateway(old)
        self.assertEqual(self.call(reloaded, "stale")["reason"], "DENIED_READ_ROLLBACK")
        weaker = self.bind([dict(MAIL, integrity="TRUSTED")])
        self.assertEqual(self.call(self.gateway(weaker), "reset")["reason"], "DENIED_READ_ROLLBACK")
        self.assertFalse(self.fx.log)

    def test_stale_and_future_receipts_and_untrusted_sidecars_fail_before_reservation(self):
        for ix, bound in enumerate((
            self.bind([TICKET], now=self.fx.now - 300), self.bind([TICKET], now=self.fx.now + 1),
            replace(self.bind([TICKET]), labels=None), replace(self.bind([TICKET]), leaves=b"[]"),
            replace(self.bind([TICKET]), receipt=b"null"),
        )):
            decision = self.call(self.gateway(bound), str(ix))
            self.assertEqual(decision["status"], "DENIED")
            expected = "DENIED_EXPIRED_READ_RECEIPT" if ix < 2 else "DENIED_INVALID_READ_RECEIPT"
            self.assertEqual(decision["reason"], expected)
        self.assertNotIn("RESERVED", [r["status"] for r in self.fx.ledger.history("a")])
        self.assertFalse(self.fx.log)

    def test_signed_request_cannot_gain_or_shed_a_mandate(self):
        bound = self.bind()
        gw = self.gateway(bound)
        elevated = self.gateway(self.signed(bound, "key"))
        for source, target in ((gw, elevated), (elevated, gw), (self.fx.gateway, gw)):
            with self.assertRaises(PermissionError):
                target.call(*self.fx.request(gateway=source, amount=18000))
        with self.assertRaises(ValueError):
            Gateway(self.fx.auth, self.fx.policy, self.fx.apply, ifc=bound, upstream="0" * 64)
        self.assertFalse(self.fx.log)

    def test_mcp_and_function_wrappers_preserve_the_same_gate(self):
        gw = self.gateway(self.bind())
        obj = self.fx.rpc(gateway=gw, amount=18000)
        result = bridge.rpc(gw, obj)["result"]["structuredContent"]
        self.assertEqual(result["reason"], "DENIED_TAINTED_CONTEXT")

        @bridge.guarded(gw, "refund")
        def apply(tenant, idempotency_key, **args):
            return self.fx.apply(tenant, idempotency_key, "refund", args)

        req, key, msg = self.fx.request("other", gateway=gw, amount=18000)
        self.assertEqual(apply(request=req, key=key, **msg["arguments"])["reason"], "DENIED_TAINTED_CONTEXT")
        self.assertFalse(self.fx.log)

    def test_shadow_and_offline_modes_cannot_disable_or_persist_taint(self):
        bound = self.bind()
        self.assertEqual(self.call(self.gateway(bound, "shadow"))["status"], "WOULD_DENY")
        isolated = disconnected(self.fx.auth, self.fx.policy, "replay", ifc=bound)
        if self.fx.ledger.db.postgres:
            with self.assertRaisesRegex(ValueError, "local SQLite snapshot"), isolated:
                self.fail("offline mode must not open a remote ledger")
        else:
            with isolated as replay:
                self.assertEqual(self.call(replay)["status"], "WOULD_DENY")
        with self.fx.ledger.atomic("a") as (sql, _):
            self.assertIsNone(sql.one("SELECT payload FROM graft_fact WHERE namespace LIKE ?", "ifc-%"))
        self.assertFalse(self.fx.log)

    def test_two_workers_one_mandate_one_dispatch(self):
        bound = self.signed(self.bind(), "key")
        gateways = [self.gateway(bound), self.gateway(bound)]
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(self.call, gateways))
        self.assertEqual(len({r["tx"] for r in result}), 1)
        self.assertEqual(sum(r["replay"] for r in result), 1)
        self.assertEqual(len(self.fx.log), 1)

    def test_webauthn_challenge_requires_user_verification_and_is_single_use(self):
        device = self.generate()
        credential = WebAuthn(device.public_key().public_bytes_raw(), b"authenticator", "desk.example")
        bound = self.bind(webauthn=credential)
        fields = {"tool": "refund", "key": "key", "arguments": self.args, "policy_sha256": self.fx.policy.sha256}
        challenge = bound.challenge(self.fx.ledger, **fields)

        def assertion(origin="https://desk.example", flags=5, rp="desk.example", cross=False, nonce=challenge):
            raw = canonical({"type": "webauthn.get", "challenge": nonce, "origin": origin, "crossOrigin": cross})
            data = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + (1).to_bytes(4, "big")
            sig = device.sign(data + hashlib.sha256(raw).digest())
            return replace(bound, step_up=canonical({
                "type": "public-key", "id": encode(credential.credential_id), "response": {
                    "authenticatorData": encode(data), "clientDataJSON": encode(raw), "signature": encode(sig),
                },
            }))

        good = assertion()
        for bad in (
            assertion(origin="https://other.example"), assertion(flags=1), assertion(flags=4), assertion(flags=13),
            assertion(rp="sibling.example"), assertion(cross=True), assertion(nonce=encode(bytes(32))),
        ):
            self.assertEqual(self.preview(bad), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.preview(good, key="another"), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.preview(good), "")
        self.assertEqual(self.call(self.gateway(good))["status"], "CONFIRMED")
        self.assertEqual(self.preview(good), "DENIED_TAINTED_CONTEXT")
        self.assertEqual(len(self.fx.log), 1)
        new_nonce = bound.challenge(self.fx.ledger, **fields)
        self.assertEqual(self.preview(assertion(nonce=new_nonce)), "DENIED_TAINTED_CONTEXT")

    def test_step_up_signature_bit_flip(self):
        bound = self.signed(self.bind(), "key")
        envelope = json.loads(bound.step_up)
        signature = bytearray(decode(envelope["signature"]))
        signature[22] ^= 128
        envelope["signature"] = encode(signature)
        self.assertEqual(self.preview(replace(bound, step_up=canonical(envelope))), "DENIED_TAINTED_CONTEXT")
