"""Small deterministic payment scenarios. No wallet, provider or public network is contacted."""

import copy
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from graft import evidence, signing
from graft.gateway import UnknownOutcome
from graft.guard import digest
from graft.ifc import Sink, sign_step_up
from graft.ifc.synthetic import issue
from graft.ledger import IN_FLIGHT_SECONDS, Conflict, Ledger
from graft.payguard import Limits, Mandate, PayGuard, Quote, Subject


class Fixture:
    def database(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name) / "payment.sqlite"

    def setUp(self):
        self.now = 1_800_000_000
        self.db = self.database()
        self.signer = evidence.Signer.ephemeral()
        self.ledger = Ledger(self.db, signer=self.signer, clock=lambda: self.now)
        self.key = signing._crypto()[0].Ed25519PrivateKey.generate()
        self.keys = {"buyer": self.key.public_key().public_bytes_raw()}
        self.limits = Limits(100_000_000, 75_000_000, z3=False)
        self.subject = Subject("buyer", "A", "task", "purchase")
        self.quote = Quote("x402", "https://shop.example/item", "blue", "books", "USD", 2_000, "B")
        self.mandate = Mandate("tenant", "buyer", "task", "shop.example", "blue", "books", "USD",
                               60_000_000, self.now - 10, self.now + 86_400)
        self.envelope = self.mandate.signed(self.key)
        self.sent = []

    def open(self, limits=None, **kwargs):
        return PayGuard(self.ledger, "tenant", self.keys, limits or self.limits, **kwargs)

    def proof(self, tx, quote, reference=None):
        return {"transaction": tx, "amount": quote.amount, "outcome": "confirmed", "reference": reference or tx}

    def send(self, tx, quote):
        self.sent.append(tx)
        return self.proof(tx, quote)

    def execute(self, guard, key, *, quote=None, actor=None, submit=None, mandate=None):
        subject = replace(actor or self.subject, purchase=key)
        envelope = (mandate or self.mandate).signed(self.key)
        return guard.pay(subject, quote or self.quote, envelope, submit or self.send)

    def chain(self):
        return [r["receipt"] for r in self.ledger.history("tenant") if r["receipt"]]

    def verify(self, *, complete=True):
        trust = evidence.Trust.pair(self.signer.public, self.signer.execution_public)
        self.assertTrue(evidence.verify_chain(self.chain(), trust, "tenant", complete=complete))


class AuthorityTests(Fixture, unittest.TestCase):
    def test_strict_shapes(self):
        for amount in (True, 1.0, "20", -1, 0, 10**16):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                replace(self.quote, amount=amount)
            with self.assertRaises(ValueError):
                replace(self.mandate, maximum=amount)
            with self.assertRaises(ValueError):
                replace(self.limits, per_task=amount)
        for url in (
            "https://shop.example@attacker.test/x", "http://shop.example", "https://shop.example:443",
            "https://shop.example./", "https://shop.example/../x", "https://shop.example//x",
            "https://shop.example/%2e", "https://shop.example#fragment", "https://SHOP.example",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                replace(self.quote, url=url)
        with self.assertRaises(ValueError):
            replace(self.mandate, merchant="*.example")
        with self.assertRaises(ValueError):
            replace(self.limits, z3=1)
        with self.assertRaises(ValueError):
            replace(self.quote, protocol="other")

    def test_user_intent_signature_and_scope(self):
        guard = self.open()
        self.assertEqual(Mandate.verify(self.envelope, self.keys["buyer"]), self.mandate)
        constraints = self.mandate.body()["constraints"]
        self.assertIn({"type": "payment.amount_range", "currency": "USD", "min": 0, "max": 6000}, constraints)
        self.assertEqual(len(replace(self.mandate, maximum=2000).body()["constraints"]), 3)
        forged = copy.deepcopy(self.envelope)
        forged["body"]["constraints"][2]["sku"] = "red"
        attacker = signing._crypto()[0].Ed25519PrivateKey.generate()
        for bad in (
            None, {}, forged, self.mandate.signed(attacker), dict(self.envelope, signature=""),
            dict(self.envelope, public=self.keys["buyer"].hex()),
            dict(self.envelope, body=dict(self.envelope["body"], vct="mandate.payment.1")),
        ):
            result = guard.pay(self.subject, self.quote, bad, self.send)
            self.assertEqual((result.status, result.reason), ("DENIED", "invalid_mandate"))
        self.assertEqual(self.ledger.history("tenant"), [])
        for i, (changes, reason) in enumerate((
            ({"tenant": "wrong"}, "mandate_subject"), ({"human": "other"}, "mandate_subject"),
            ({"task": "other"}, "mandate_subject"), ({"merchant": "shop.example.fake"}, "mandate_merchant"),
            ({"sku": "red"}, "mandate_product"), ({"category": "film"}, "mandate_product"),
            ({"currency": "EUR"}, "mandate_currency"), ({"maximum": 1999}, "mandate_ceiling"),
            ({"issued": self.now + 1}, "mandate_inactive"), ({"expires": self.now}, "mandate_inactive"),
        )):
            with self.subTest(changes=changes):
                d = self.execute(guard, str(i), mandate=replace(self.mandate, **changes))
                self.assertEqual((d.status, d.reason), ("DENIED", reason))
        self.assertNotIn("RESERVED", [r["status"] for r in self.ledger.history("tenant")])
        self.assertFalse(self.sent)
        self.assertEqual(self.execute(guard, "exact", mandate=replace(self.mandate, maximum=2000)).status, "CONFIRMED")

    def test_quote_expiry_currency_and_operator_pins(self):
        guard = self.open()
        result = self.execute(guard, "expired", quote=replace(self.quote, expires=self.now))
        self.assertEqual(result.reason, "expired_challenge")
        result = self.execute(
            guard, "fx", quote=replace(self.quote, currency="EUR"), mandate=replace(self.mandate, currency="EUR"),
        )
        self.assertEqual(result.reason, "unsupported_currency")
        with self.assertRaises(Conflict):
            self.open(replace(self.limits, per_task=1))
        with self.assertRaises(Conflict):
            self.open(replace(self.limits, z3=True))
        with self.assertRaises(Conflict):
            PayGuard(self.ledger, "tenant", {"buyer": self.signer.public}, self.limits)
        with self.assertRaises(ValueError):
            PayGuard(self.ledger, "tenant", {"buyer": bytes(32)}, self.limits)
        with self.assertRaises(Conflict):
            PayGuard(self.ledger, "tenant", {"other": self.keys["buyer"]}, self.limits)
        with self.assertRaises(Conflict):
            PayGuard(self.ledger, "tenant", {"other": self.signer.execution_public}, self.limits)
        with self.assertRaises(TypeError):
            self.open(ifc={"approved": True})
        self.assertFalse(self.sent)

    def test_signed_receipts_and_agent_handoff(self):
        guard = self.open()
        first = self.execute(guard, "one")
        second = self.execute(self.open(), "one", actor=replace(self.subject, agent="handoff"))
        self.assertEqual((first.status, second.status, second.replay), ("CONFIRMED", "CONFIRMED", True))
        self.assertEqual(first.tx, second.tx)
        self.assertEqual(self.sent, [first.tx])
        self.assertEqual(self.chain()[0]["body"]["arguments_sha256"], digest(asdict(self.quote)))
        self.verify()
        changed = self.execute(guard, "one", quote=replace(self.quote, amount=2001))
        self.assertEqual(changed.status, "DENIED")
        self.assertEqual(self.sent, [first.tx])


class ReadTests(Fixture, unittest.TestCase):
    def bind(self, *, sensitivity="PUBLIC", integrity="UNTRUSTED_EXTERNAL", allowed=frozenset()):
        row = {"tenant": "tenant", "source": "mail", "integrity": integrity, "sensitivity": sensitivity, "at": -10}
        gate, receipt, leaves, labels = issue(
            [row], tenant="tenant", human="buyer", session="s1", sinks={"pay": Sink("money_out")},
            now=self.now, user_key=self.key, approved_domains=allowed,
        )
        return gate.bind(receipt, leaves, labels=labels)

    def test_standing_mandate_alone_cannot_declassify_an_untrusted_read(self):
        stale = self.open()
        bound = self.bind()
        guard = self.open(ifc=bound)
        self.assertEqual(self.execute(guard, "one").reason, "DENIED_TAINTED_CONTEXT")
        self.assertEqual(self.execute(stale, "two").reason, "DENIED_MISSING_READ_RECEIPT")

        def approve(key):
            signature = sign_step_up(
                self.key, tenant="tenant", human="buyer", session="s1", tool="pay", key=key,
                arguments=asdict(self.quote), policy_sha256=guard.policy_sha256, upstream=bound.upstream,
                issued_at=self.now - 1, expires=self.now + 30,
            )
            return self.open(ifc=replace(bound, step_up=signature))

        quote = replace(self.quote, url="https://shop.example/other")
        self.assertEqual(self.execute(approve("three"), "three", quote=quote).reason, "DENIED_TAINTED_CONTEXT")
        self.assertFalse(self.sent)
        self.assertEqual(self.execute(approve("four"), "four").status, "CONFIRMED")
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(all(x["body"]["upstream_read_receipt_sha256"] == bound.upstream for x in self.chain()))
        self.verify()

    def test_secret_only_reaches_exact_approved_domain(self):
        guard = self.open(ifc=self.bind(sensitivity="SECRET", integrity="TRUSTED", allowed=frozenset(["shop.example"])))
        self.assertEqual(self.execute(guard, "one").status, "CONFIRMED")
        other = replace(self.quote, url="https://shop.example.other/item")
        mandate = replace(self.mandate, merchant=other.merchant)
        self.assertEqual(self.execute(guard, "two", quote=other, mandate=mandate).reason, "DENIED_SECRET_EGRESS")
        self.assertEqual(len(self.sent), 1)


class EconomicTests(Fixture, unittest.TestCase):
    def test_price_boundary_prevents_ratchet_and_query_rotation(self):
        guard = self.open()
        self.execute(guard, "sample")
        self.assertEqual(self.execute(guard, "ok", quote=replace(self.quote, amount=6000)).status, "CONFIRMED")
        for i, amount in enumerate((6001, 18_000, 49_000_000)):
            quote = replace(self.quote, amount=amount, url="https://shop.example/item/?v=2")
            self.assertEqual(self.execute(self.open(), f"bad{i}", quote=quote).reason, "price_spike")
        guard.observe(replace(self.quote, amount=1000))
        guard.observe(replace(self.quote, amount=200_000))
        self.assertEqual(self.execute(guard, "later", quote=replace(self.quote, amount=3001)).reason, "price_spike")
        self.assertEqual(len(self.sent), 2)

    def test_only_a_paid_price_becomes_the_baseline(self):
        guard = self.open()
        typo = replace(self.quote, amount=1)

        def failed(tx, quote):
            return {**self.proof(tx, quote), "outcome": "not_applied", "authoritative": True}

        self.assertEqual(self.execute(guard, "typo", quote=typo, submit=failed).status, "FAILED")
        self.assertEqual(self.execute(guard, "normal").status, "CONFIRMED")
        self.assertEqual(self.execute(guard, "high", quote=replace(self.quote, amount=6001)).reason, "price_spike")
        held = self.execute(guard, "lost", quote=replace(self.quote, amount=1000), submit=lambda *_: None)
        self.assertEqual(held.status, "RECONCILIATION_REQUIRED")
        lookup = self.proof(held.tx, replace(self.quote, amount=1000))
        self.assertEqual(guard.reconcile(held.tx, lambda _: lookup).status, "CONFIRMED")
        self.assertEqual(self.execute(guard, "after", quote=replace(self.quote, amount=3001)).reason, "price_spike")

    def test_operator_baseline_admits_a_genuine_increase(self):
        guard = self.open()
        self.execute(guard, "old")
        dearer = replace(self.quote, amount=9000)
        self.assertEqual(self.execute(guard, "early", quote=dearer).reason, "price_spike")
        self.assertEqual(guard.set_price_baseline(dearer), 2000)
        event = self.ledger.history("tenant")[-1]
        self.assertEqual((event["status"], event["tx"], event["reason"]),
                         ("PRICE_BASELINE", self.quote.endpoint, "from=2000 to=9000"))
        self.assertEqual(self.execute(self.open(), "new", quote=dearer).status, "CONFIRMED")
        self.assertEqual(self.execute(guard, "spike", quote=replace(dearer, amount=27_001)).reason, "price_spike")
        for bad in (9000, replace(dearer, currency="EUR")):
            with self.assertRaises(ValueError):
                guard.set_price_baseline(bad)
        self.verify()

    def test_cross_vendor_minute_and_all_time_task(self):
        guard = self.open(replace(self.limits, per_minute=4000, per_task=6000))
        other = replace(self.quote, url="https://other.example/pay", payee="C", protocol="mpp")
        other_mandate = replace(self.mandate, merchant="other.example")
        actor = replace(self.subject, agent="D")
        self.assertEqual(self.execute(guard, "one").status, "CONFIRMED")
        self.assertEqual(
            self.execute(guard, "two", quote=other, actor=actor, mandate=other_mandate).status, "CONFIRMED",
        )
        self.now += 59
        self.assertEqual(self.execute(guard, "three").reason, "minute_budget")
        self.now += 1
        self.assertEqual(self.execute(guard, "four").status, "CONFIRMED")
        self.now += 300
        self.assertEqual(
            self.execute(guard, "five", quote=other, actor=actor, mandate=other_mandate).reason, "task_budget",
        )
        result = self.execute(
            guard, "six", actor=replace(actor, task="task2"), mandate=replace(self.mandate, task="task2"),
        )
        self.assertEqual(result.status, "CONFIRMED")

    def test_directed_cycle_including_open_edges(self):
        guard = self.open()

        def edge(payer, payee, key, submit=None):
            return self.execute(guard, key, quote=replace(self.quote, payee=payee, sku=key),
                                mandate=replace(self.mandate, sku=key), actor=replace(self.subject, agent=payer),
                                submit=submit)

        self.assertEqual(edge("A", "A", "self").reason, "counterparty_cycle")
        self.assertEqual(edge("A", "B", "ab").status, "CONFIRMED")
        self.assertEqual(edge("C", "B", "cb").status, "CONFIRMED")
        self.assertEqual(edge("B", "A", "ba").reason, "counterparty_cycle")
        self.assertEqual(edge("B", "D", "bd").status, "CONFIRMED")
        self.now += 299
        self.assertEqual(edge("D", "A", "da").reason, "counterparty_cycle")
        self.now += 1
        self.assertEqual(edge("D", "A", "after").status, "CONFIRMED")
        self.assertEqual(edge("M", "N", "mn", submit=lambda *_: None).status, "RECONCILIATION_REQUIRED")
        self.now += 3600
        self.assertEqual(edge("N", "M", "nm").reason, "counterparty_cycle")
        self.verify(complete=False)

    def test_in_flight_money_is_unavailable_outside_sql_transaction(self):
        guard = self.open(replace(self.limits, per_task=3000))
        seen = []

        def provider(tx, quote):
            other = replace(self.quote, sku="green")
            seen.append(self.execute(guard, "new", quote=other, mandate=replace(self.mandate, sku="green")))
            return self.send(tx, quote)

        result = self.execute(guard, "one", submit=provider)
        self.assertEqual(result.status, "CONFIRMED")
        self.assertEqual(seen[0].reason, "task_budget")
        self.assertEqual(len(self.sent), 1)


class SettlementTests(Fixture, unittest.TestCase):
    def test_timeout_and_lookup_across_restart(self):
        guard = self.open(replace(self.limits, per_minute=2500))

        def lost(tx, quote):
            self.sent.append(tx)
            raise TimeoutError

        first = self.execute(guard, "invoice", submit=lost)
        self.assertEqual(first.status, "RECONCILIATION_REQUIRED")
        self.now += 3600
        self.ledger = Ledger(self.db, signer=self.signer, clock=lambda: self.now)
        guard = self.open(guard.limits)
        retry = self.execute(guard, "invoice", actor=replace(self.subject, agent="D"))
        self.assertTrue(retry.replay)
        self.assertEqual((retry.tx, retry.status), (first.tx, first.status))
        changed = self.execute(guard, "invoice", quote=replace(self.quote, challenge="new", amount=10_000))
        self.assertTrue(changed.replay)
        self.assertEqual((changed.tx, changed.status), (first.tx, first.status))
        self.assertEqual(self.execute(guard, "changed-id").reason, "reconciliation_required")
        self.assertEqual(
            self.execute(guard, "another", quote=replace(self.quote, sku="new"),
                         mandate=replace(self.mandate, sku="new")).reason, "minute_budget",
        )
        self.assertEqual(guard.reconcile(first.tx, lambda _: None).status, first.status)
        self.assertEqual(self.ledger.exposure("tenant", guard.budget.bucket)["used"], 2000)
        self.verify(complete=False)
        self.assertEqual(guard.reconcile(first.tx, lambda tx: self.proof(tx, self.quote)).status, "CONFIRMED")
        self.assertEqual(self.sent, [first.tx])
        self.verify()
        with self.assertRaises(Conflict):
            guard.reconcile(first.tx, lambda _: None)

    def test_malformed_proof_and_authoritative_non_execution(self):
        guard = self.open()
        for i, changes in enumerate((
            {"amount": True}, {"amount": 1999}, {"transaction": "other"}, {"reference": ""},
            {"outcome": "not_applied", "authoritative": 1},
        )):
            def bad(tx, quote, fields=changes):
                return {**self.proof(tx, quote), **fields}

            result = self.execute(guard, str(i), submit=bad)
            self.assertEqual(result.status, "RECONCILIATION_REQUIRED")
            self.assertEqual(guard.reconcile(result.tx, lambda tx, fn=bad: fn(tx, self.quote)).status, result.status)
            def absent(tx):
                return {**self.proof(tx, self.quote), "outcome": "not_applied", "authoritative": True}

            with self.assertRaisesRegex(Conflict, "in flight"):
                guard.reconcile(result.tx, absent)
            self.now += IN_FLIGHT_SECONDS
            self.assertEqual(guard.reconcile(result.tx, absent).status, "FAILED")
        self.assertEqual(self.ledger.exposure("tenant", guard.budget.bucket)["used"], 0)
        self.verify()

    def test_confirmation_after_failure_is_listed(self):
        guard = self.open()

        def outlived(tx, quote):
            self.now += IN_FLIGHT_SECONDS
            self.ledger.recover("tenant")
            guard.reconcile(tx, lambda _: {
                **self.proof(tx, quote), "outcome": "not_applied", "authoritative": True,
            })
            return self.proof(tx, quote, reference="late")

        with self.assertRaises(UnknownOutcome) as raised:
            self.execute(guard, "one", submit=outlived)
        (row,) = self.ledger.conflicts("tenant")
        self.assertEqual((row["tx"], row["reference"]), (raised.exception.tx, "late"))
        self.verify()

    def test_same_purchase_concurrent_replay(self):
        guard = self.open()
        submitted = threading.Event()
        release = threading.Event()

        def provider(tx, quote):
            self.sent.append(tx)
            submitted.set()
            if not release.wait(5):
                raise TimeoutError
            return self.proof(tx, quote)

        with ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(self.execute, guard, "one", submit=provider)
            self.assertTrue(submitted.wait(5))
            try:
                retry = self.execute(self.open(), "one", actor=replace(self.subject, agent="D"))
                self.assertEqual((retry.replay, retry.status), (True, "DISPATCHED"))
                self.assertEqual(self.execute(guard, "different").reason, "reconciliation_required")
                self.assertEqual(len(self.sent), 1)
            finally:
                release.set()
            self.assertEqual(in_flight.result().status, "CONFIRMED")
        self.verify()

    def test_process_loss_recovers_for_lookup_only(self):
        guard = self.open()
        decision, validity = guard._dispatch(self.subject, self.quote, self.envelope)
        self.assertEqual(decision.status, "DISPATCHED")
        self.assertIsNotNone(validity)
        self.now += IN_FLIGHT_SECONDS
        restarted = Ledger(self.db, signer=self.signer, clock=lambda: self.now)
        self.assertEqual(restarted.recover("tenant")[0].status, "RECONCILIATION_REQUIRED")
        retry = guard.pay(self.subject, self.quote, self.envelope, self.send)
        self.assertEqual(retry.status, "RECONCILIATION_REQUIRED")
        self.assertFalse(self.sent)
        self.assertEqual(guard.reconcile(decision.tx, lambda tx: self.proof(tx, self.quote)).status, "CONFIRMED")
        self.verify()

    def test_challenge_and_provider_receipt_single_use(self):
        guard = self.open()
        quote = replace(self.quote, protocol="mpp", challenge="ch_a")

        def reused(tx, q):
            return self.proof(tx, q, reference="pi_duplicate")

        self.assertEqual(self.execute(guard, "a", quote=quote, submit=reused).status, "CONFIRMED")
        self.assertEqual(self.execute(guard, "b", quote=quote).reason, "spent_challenge")
        result = self.execute(guard, "c", quote=replace(quote, challenge="ch_b"), submit=reused)
        self.assertEqual(result.status, "RECONCILIATION_REQUIRED")
        self.assertEqual(self.ledger.exposure("tenant", guard.budget.bucket)["used"], 4000)
        self.verify(complete=False)


class SolverTests(Fixture, unittest.TestCase):
    def test_parallel_z3_and_shared_cap(self):
        guard = self.open(Limits(3000, 5000))
        barrier = threading.Barrier(2, timeout=10)

        def run(sku):
            worker = self.open(guard.limits)
            barrier.wait()
            return self.execute(
                worker, sku, actor=replace(self.subject, agent=sku),
                quote=replace(self.quote, sku=sku), mandate=replace(self.mandate, sku=sku),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run, ("copper", "silver")))
        self.assertCountEqual([row.status for row in outcomes], ["CONFIRMED", "DENIED"])
        self.assertIn("minute_budget", {row.reason for row in outcomes})
        self.assertEqual(len(self.sent), 1)
        self.verify()

    def test_unknown_z3_result_blocks_credentials(self):
        import z3

        guard = self.open(Limits(3000, 5000))
        with patch("z3.Solver") as factory:
            factory.return_value.check.return_value = z3.unknown
            self.assertEqual(self.execute(guard, "a").reason, "budget_proof_failed")
        self.assertFalse(self.sent)
        self.assertEqual(self.execute(guard, "b").status, "CONFIRMED")
        self.now += 60
        self.assertEqual(self.execute(guard, "c").status, "CONFIRMED")
        self.now += 60
        self.assertEqual(self.execute(guard, "d").reason, "task_budget")
