"""Small synthetic contracts for authenticated custody, recovery and policy semantics."""

import copy
import hashlib
import http.client
import importlib.util
import io
import json
import socket
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.resources import files
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from graft import evidence, policy
from graft.bridge import rpc
from graft.cascade import Meter, Signals, route
from graft.gateway import Gateway, disconnected, tool_call
from graft.guard import canonical
from graft.identity import Request, sign_request
from graft.ledger import Conflict, Ledger
from graft.showcase import PACKS, FictionalService, isolated, run_case
from graft.studio import ASSETS, Handler, local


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


class Studio(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class QuietHandler(Handler):
            def log_message(self, *args):
                pass

        cls.server = local(QuietHandler)
        cls.addClassCleanup(cls.server.server_close)
        worker = Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(cls.server.shutdown)

    def request(self, path, body=None, *, status=200, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            if isinstance(body, dict):
                body = canonical(body)
            conn.request("GET" if body is None else "POST", path, body,
                         {"Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, raw[:400])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw
        finally:
            conn.close()

    def test_idle_connections_do_not_block_the_page(self):
        with socket.create_connection(self.server.server_address), socket.create_connection(self.server.server_address):
            started = time.monotonic()
            self.request("/")
        self.assertLess(time.monotonic() - started, 2.5, "each idle connection waits 5 seconds for a request")

    def test_packaged_web_assets(self):
        bundled = {f.name for f in files("graft").joinpath("web").iterdir() if f.is_file()}
        self.assertEqual(bundled, {name for name, _ in ASSETS.values()})
        for url in ("/", "/studio", "/pilot", "/store"):
            self.assertIn(b"Graft Studio", self.request(url))

    def test_assets_and_request_boundaries(self):
        for path in ASSETS:
            self.assertTrue(self.request(path))
        self.assertIn(b"Read-to-Write Observatory", self.request("/"))
        self.assertIn(b"/observatory.js", self.request("/"))
        self.assertEqual(self.request("/capabilities"), {"z3": importlib.util.find_spec("z3") is not None})
        self.assertEqual(set(self.request("/packs")), set(PACKS))
        self.request("/../studio.py", status=404)
        self.request("/", headers={"Host": "invalid.example"}, status=403)
        self.request("/", headers={"Origin": "https://invalid.example"}, status=403)
        self.request("/observatory", {}, headers={"Sec-Fetch-Site": "cross-site"}, status=403)
        self.request("/observatory", {}, headers={"Content-Type": "text/plain"}, status=403)
        self.request("/observatory", b" " * 32769, status=413)
        self.request("/observatory", b'{"mode":"clean","mode":"tamper"}', status=400)
        self.request("/observatory", {"mode": "unknown"}, status=400)
        self.request("/observatory", {"mode": "clean", "url": "unregistered"}, status=400)
        self.request("/simulate", {"scenario": "billing", "source": '{"id":0,"id":1}'}, status=400)
        self.request("/recovery", {"scenario": "billing", "fault": "standard"}, status=400)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_policy_drafts_and_recovery_use_independent_ledgers(self):
        spec = PACKS["billing"].spec("billing")
        spec["limit"] = 45000
        data = self.request("/simulate", {"scenario": "billing", "source": json.dumps(spec)})
        self.assertTrue(data["diff"]["migration_required"])
        self.assertEqual(data["transactions"][-1]["used"], 40000)
        self.assertEqual(data["transactions"][-1]["shadow"], "WOULD_ALLOW")
        self.assertTrue(data["evidence"]["valid"])
        self.assertEqual(len(evidence.decode(canonical(data["evidence"]["receipts"]))), 4)
        spec["rules"]["refund"]["role"] = "supervisor"
        changed = self.request("/simulate", {"scenario": "billing", "source": json.dumps(spec)})
        self.assertEqual(changed["transactions"][1]["reason"], "role_required")
        self.assertEqual(changed["transactions"][1]["shadow"], "WOULD_DENY")
        self.assertFalse(changed["evidence"]["receipts"])
        lost = self.request("/recovery", {"scenario": "billing", "fault": "lost-reply"})
        self.assertEqual(lost["exposure"]["used"], 20000)
        self.assertTrue(lost["experiment"]["retry"]["replay"])
        self.assertEqual(lost["provider_records"], 1)

    @staticmethod
    def read(data, receipt):
        from graft.ifc import ReadTrust, verify_read

        pub = data["public_keys"]
        body = json.loads(receipt)["body"]
        trust = ReadTrust(bytes.fromhex(pub["reader"]), data["source"]["sha256"], body["scope_policy_sha256"],
                          label_authority=bytes.fromhex(pub["labels"]))
        return verify_read(receipt, data["leaves"].encode(), trust, session=body["session"],
                           labels=data["signed_labels"].encode())

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_confirmed_trace_round_trips_through_the_cli(self):
        from graft.cli import main

        data = self.request("/observatory", {"mode": "clean"})
        read = self.read(data, data["read_receipt"].encode())
        self.assertEqual(read.upstream, data["ifc"]["upstream"])
        self.assertEqual(read.merkle_root, data["ifc"]["merkle_root"])
        self.assertEqual(len(read.spans), len(data["source"]["spans"]))
        for span in data["source"]["spans"]:
            raw = span["artifact"].encode()
            self.assertEqual((span["sha256"], span["start"], span["end"]),
                             (hashlib.sha256(raw).hexdigest(), 0, len(raw)))
            self.assertIn((span["sha256"], span["start"], span["end"]), read.spans)
        self.assertEqual(data["authorization"]["body"]["upstream_read_receipt_sha256"], read.upstream)
        self.assertEqual(data["execution"]["body"]["upstream_read_receipt_sha256"], read.upstream)
        with tempfile.TemporaryDirectory() as tmp:
            trust, chain = Path(tmp) / "trust.json", Path(tmp) / "chain.json"
            chain.write_bytes(data["chain_canonical"].encode())
            trust.write_text(json.dumps(data["trust"], indent=2))
            with redirect_stdout(io.StringIO()) as output:
                status = main(["verify-chain", str(chain), "--trust", str(trust), "--tenant", data["tenant"],
                               "--root", data["verification"]["chain_root"], "--upstream", read.upstream,
                               "--confirmed"])
            self.assertEqual(status, 0)
            self.assertTrue(json.loads(output.getvalue())["valid"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_tampering_and_injection_have_distinct_evidence(self):
        corrupted = self.request("/observatory", {"mode": "tamper"})
        raw = bytearray(corrupted["read_receipt"].encode())
        self.assertFalse(corrupted["verification"]["read"])
        self.assertEqual(corrupted["dispatches"], 0)
        self.assertIsNone(corrupted["reservation"])
        with self.assertRaises(ValueError):
            self.read(corrupted, bytes(raw))
        self.assertEqual(corrupted["tamper"]["xor"], 1)
        raw[corrupted["tamper"]["byte_index"]] ^= 1
        self.read(corrupted, bytes(raw))
        injected = self.request("/observatory", {"mode": "injection"})
        self.assertTrue(injected["verification"]["read"])
        self.assertFalse(injected["ifc"]["allowed"])
        self.assertIsNone(injected["authorization"])
        self.assertEqual(injected["dispatches"], 0)
        approved = self.request("/observatory", {"mode": "step_up"})
        self.assertEqual(injected["ifc"]["merkle_root"], approved["ifc"]["merkle_root"])
        self.assertTrue(approved["step_up_mandate"])
        self.assertTrue(approved["verification"]["confirmed"])
        self.assertEqual(approved["dispatches"], 1)

    @unittest.skipUnless(importlib.util.find_spec("z3"), "x402 requires the solver extra")
    def test_x402_mandate_price_and_uncertain_execution(self):
        from graft.payguard import Mandate

        for mode, status, amount, calls in (
            ("x402", "CONFIRMED", 2000, 1),
            ("price_jump", "DENIED", 49_000_000, 0),
            ("timeout", "RECONCILIATION_REQUIRED", 2000, 1),
        ):
            with self.subTest(mode=mode):
                data = self.request("/observatory", {"mode": mode})
                self.assertEqual(data["status"], status)
                self.assertEqual(data["dispatches"], calls)
                self.assertTrue(data["ifc"]["allowed"])
                self.assertEqual(data["verification"]["confirmed"], mode == "x402")
                payment = data["payment"]
                self.assertEqual(payment["quote"]["amount"], amount)
                mandate = Mandate.verify(payment["mandate"], bytes.fromhex(data["public_keys"]["human"]))
                self.assertEqual(mandate.merchant, "forecast.example")
                self.assertEqual(mandate.maximum, 50_000_000)
                self.assertEqual(payment["retry_deduplicated"], mode == "timeout")
                if calls:
                    self.assertTrue(data["verification"]["chain"])
                    self.assertEqual(data["reservation"]["used"], 2000)
                    self.assertEqual(data["events"].count("DISPATCHED"), 1)
                else:
                    self.assertEqual(data["reason"], "price_spike")
                    self.assertIsNone(data["reservation"])
                    self.assertFalse(data["chain"])
        partition = self.request("/observatory", {"mode": "cross_tenant"})
        self.assertEqual(partition["reason"], "DENIED_CROSS_TENANT")
        self.assertEqual(partition["dispatches"], 0)

    def store(self, action, value="", **kwargs):
        return self.request("/store", {"action": action, "value": value}, **kwargs)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_charges_only_within_the_customers_approval(self):
        self.store("reset")
        self.assertEqual(self.store("buy")["reason"], "approval_required")
        self.store("approve", "5000")
        self.store("price", "7900")
        self.assertEqual(self.store("buy")["reason"], "mandate_ceiling")
        self.assertEqual(self.store("view")["charges"], 0)
        self.store("price", "4800")
        self.assertEqual(self.store("buy")["status"], "CONFIRMED")
        self.assertEqual(self.store("buy")["reason"], "approval_required", "an approval buys one order")
        self.store("approve", "100000")
        self.store("price", "20000")
        self.assertEqual(self.store("buy")["reason"], "price_spike")
        shop = self.store("view")
        self.assertEqual(shop["charges"], 1)
        self.assertEqual([r["status"] for r in shop["records"]], ["DENIED", "DENIED", "CONFIRMED", "DENIED", "DENIED"])
        for record in shop["records"]:
            with self.subTest(order=record["order"]):
                self.assertTrue(self.store("verify", json.dumps(record))["valid"])
        self.store("reset")
        self.assertFalse(self.store("verify", json.dumps(shop["records"][2]))["valid"], "keys belong to one shop")

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_ledger_refuses_a_second_order_for_one_approval(self):
        from graft.store import Store

        shop = Store()
        shop.approve(5000)
        used = shop.approval
        self.assertEqual(shop.buy()["status"], "CONFIRMED")
        shop.approval = used
        self.assertEqual(shop.buy()["reason"], "spent_challenge")
        self.assertEqual(shop.charges, 1)
        shop.approve(5000)
        self.assertNotEqual(shop.approval, used)
        self.assertEqual(shop.buy()["status"], "CONFIRMED")
        for record in shop.records:
            self.assertTrue(shop.verify(json.dumps(record))["valid"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_reports_an_unclear_charge_as_unknown(self):
        from graft.store import Store

        def lost(tx, quote):
            raise TimeoutError

        def failed(tx, quote):
            return {"transaction": tx, "amount": quote.amount, "outcome": "not_applied", "authoritative": True,
                    "reference": "none"}

        for charge, status in ((lost, "RECONCILIATION_REQUIRED"), (failed, "FAILED")):
            with self.subTest(status):
                shop = Store()
                shop._charge = charge
                shop.approve(5000)
                self.assertEqual(shop.buy()["status"], status)
                (record,) = shop.records
                self.assertNotIn("refusal", record)
                self.assertIsNone(shop.view()["approved"], "the approval is used up")
                self.assertTrue(shop.verify(json.dumps(record))["valid"])
                self.assertFalse(shop.verify(json.dumps({**record, "status": "CONFIRMED"}))["valid"])
                self.assertFalse(shop.verify(json.dumps({**record, "receipts": record["receipts"][:1]}))["valid"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_stops_showing_an_expired_approval(self):
        from graft.store import Store

        shop = Store()
        shop.approve(5000)
        self.assertEqual(shop.view()["approved"], 5000)
        with patch("time.time", return_value=time.time() + 3601):
            self.assertIsNone(shop.view()["approved"])
            self.assertIsNone(shop.view()["expires"])
            self.assertEqual(shop.buy()["reason"], "mandate_inactive")
            self.assertTrue(shop.verify(json.dumps(shop.records[0]))["valid"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_rejects_changed_records(self):
        self.store("reset")
        self.store("approve", "90000")
        self.store("price", "100000")
        self.store("buy")
        self.store("approve", "5000")
        self.store("price", "7900")
        self.store("buy")
        self.store("price", "4800")
        self.store("buy")
        larger, refused, paid = self.store("view")["records"]
        # The same bytes, spelled with different unused bits in the last base64 character.
        sig = refused["refusal"]["signature"]
        respelled = sig[:-3] + chr(ord(sig[-3]) + 1) + "=="
        for record in (larger, refused, paid):
            self.assertTrue(self.store("verify", json.dumps(record))["valid"])

        def changed(record, *path, value):
            copy = json.loads(json.dumps(record))
            target = copy
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return copy

        for name, record in {
            "refused amount": changed(refused, "quote", "amount", value=49_000_000),
            "refusal reason": changed(refused, "refusal", "body", "reason", value="price_spike"),
            "refused order": changed(refused, "order", value="order-9"),
            "refused approval": changed(refused, "approval", value=None),
            "refused other approval": changed(refused, "approval", value=larger["approval"]),
            "refused note": changed(refused, "note", value="customer agreed"),
            "refusal note": changed(refused, "refusal", "note", value="customer agreed"),
            "refusal signature spelling": changed(refused, "refusal", "signature", value=respelled),
            "refused status": changed(refused, "status", value="CONFIRMED"),
            "paid amount": changed(paid, "quote", "amount", value=1),
            "paid limit": changed(paid, "approval", "body", "constraints", 2, "maximum_micros", value=90_000_000),
            "paid other approval": changed(paid, "approval", value=larger["approval"]),
            "paid refunded": changed(paid, "refunded", value=True),
            "paid and refused": changed(paid, "refusal", value=refused["refusal"]),
            "paid term left out": {**paid, "quote": {k: v for k, v in paid["quote"].items() if k != "tool"}},
            "paid order": changed(paid, "order", value="order-9"),
            "paid receipts": changed(paid, "receipts", value=paid["receipts"][:1]),
            "paid outcome": changed(paid, "receipts", 1, "body", "status", value="FAILED"),
        }.items():
            with self.subTest(name):
                self.assertFalse(self.store("verify", json.dumps(record))["valid"])
        added = self.store("verify", json.dumps({**paid, "refunded": True}))["checks"]
        self.assertEqual([name for name, ok in added.items() if not ok], ["fields"])
        for junk in ("", "[]", "{}", "null", '{"quote":1}'):
            self.assertFalse(self.store("verify", junk)["valid"])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_store_rejects_bad_input(self):
        for action, value in (("approve", "0"), ("approve", "-1"), ("price", "100001"), ("price", "4.5"),
                              ("price", "\u0664"), ("refund", "")):
            with self.subTest(action=action, value=value):
                self.store(action, value, status=400)
        self.request("/store", {"action": "buy", "value": "", "price": "1"}, status=400)

    def test_cli_selects_the_local_studio(self):
        from graft import cli

        with patch("graft.studio.serve", return_value=0) as serve:
            with patch("importlib.util.find_spec", return_value=None), redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(cli.main(["studio"]), 2)
                self.assertIn("graft-sh[studio]", errors.getvalue())
                serve.assert_not_called()
            with patch("importlib.util.find_spec", return_value=object()):
                self.assertEqual(cli.main(["studio"]), 0)
                serve.assert_called_once_with()
                for view, path in (("refunds", "/studio"), ("pilot", "/pilot"), ("store", "/store")):
                    serve.reset_mock()
                    self.assertEqual(cli.main(["studio", "--view", view]), 0)
                    serve.assert_called_once_with(path)
