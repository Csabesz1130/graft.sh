import importlib.util
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from graft import signing
from graft.guard import Guard, report, verify
from graft.proxy import http_server, rpc
from tests.test_saas_billing import desk, invoice


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.box = desk(
            invoices={
                "A": invoice(32500, "2026-11-02"),
                "B": invoice(22500, "2026-10-01"),
            }
        )
        self.cash = {"invoice_id": "A", "amount": 200, "reason": "overcharge"}
        self.credit = {"invoice_id": "B", "amount": 100, "reason": "overcharge"}

    def test_sandbox_failure_never_dispatches_in_enforce_mode(self):
        for refusal in ({"ok": False}, {"isError": True}, {"error": "declined"}):
            with self.subTest(refusal=refusal):
                self.box.call = lambda *_, response=refusal: response
                guard = Guard(self.box, mode="enforce", session="s")
                reply = guard.invoke("refund_invoice", self.cash, self.fail)
                self.assertEqual(reply["error"], "policy_refused")
                self.assertTrue(reply["untouched"])
                shadow = Guard(self.box, mode="shadow", session="s")
                self.assertEqual(shadow.invoke("refund_invoice", self.cash, lambda: "forwarded"), "forwarded")
                self.assertTrue(shadow.events[-1]["violation"])

    def test_shadow(self):
        guard = Guard(self.box, session="s")
        calls = []

        @guard.wrap("refund_invoice")
        def refund(**args):
            calls.append(args)
            return "forwarded"

        self.assertEqual(refund(**self.cash), "forwarded")
        self.assertEqual(
            guard.intercept(
                {"name": "issue_credit", "input": self.credit},
                lambda n, a: "also forwarded",
            ),
            "also forwarded",
        )
        self.assertEqual(
            report([guard]),
            {"sessions": 1, "calls": 2, "violations": 1, "attempted_usd_cents": 10000,
             "unpriced_violations": 0},
        )
        self.assertEqual(calls, [self.cash])

    def test_enforce(self):
        guard = Guard(self.box, session="s", mode="enforce")
        self.assertTrue(guard.invoke("issue_credit", self.cash, self.fail)["untouched"])
        self.assertEqual(guard.handoff(), self.box.state)
        guard.intercept(
            {
                "function": {
                    "name": "refund_invoice",
                    "arguments": json.dumps(self.cash),
                }
            },
            lambda n, a: {"ok": True},
        )
        self.assertTrue(
            guard.invoke("issue_credit", self.credit, self.fail)["untouched"]
        )
        with self.assertRaises(ValueError):
            guard.handoff()

    def test_ambiguous_callback(self):
        guard = Guard(self.box, session="s", mode="enforce")

        def timeout():
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            guard.invoke("refund_invoice", self.cash, timeout)
        self.assertEqual(
            guard.invoke("refund_invoice", self.cash, self.fail)["error"],
            "reconciliation_required",
        )

    def test_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            key = Path(d) / "key"
            if importlib.util.find_spec("cryptography") is None:
                with self.assertRaises(signing.SigningError):
                    signing.keygen(key)
                return
            public = signing.keygen(key)
            guard = Guard(
                self.box,
                session="s",
                mode="enforce+receipt",
                key=key,
                upstream_read_receipt_sha256="b" * 64,
            )
            guard.invoke("refund_invoice", self.cash)
            receipt = guard.receipts[0]
            self.assertTrue(verify(receipt, public))
            receipt["body"]["tool"] = "issue_credit"
            self.assertFalse(verify(receipt, public))

    def test_rpc_and_http(self):
        guard = Guard(self.box, session="s", mode="enforce")
        request = {
            "id": 1,
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": "issue_credit", "arguments": self.cash},
        }
        self.assertTrue(rpc(guard, request, self.fail)["result"]["isError"])
        with http_server(lambda m: rpc(guard, m)) as server:
            worker = threading.Thread(target=server.handle_request, daemon=True)
            worker.start()
            url = f"http://127.0.0.1:{server.server_port}/mcp"
            with urllib.request.urlopen(
                url, json.dumps(request).encode(), timeout=3
            ) as reply:
                self.assertTrue(json.load(reply)["result"]["isError"])
            worker.join(3)


class Shop:
    """A minimal sandbox with one write and one read."""

    tools = [{"type": "function", "function": {"name": name}} for name in ("refund_order", "look_up")]
    mutating = {"refund_order"}

    def __init__(self, state):
        self.state = state

    def preconditions(self, name, args):
        order = self.state["orders"][args["order_id"]]
        if name == "refund_order" and order["refunded"] + args["cents"] > order["total"]:
            return "over the order total"

    def call(self, name, args):
        if name == "refund_order":
            self.state["orders"][args["order_id"]]["refunded"] += args["cents"]
        return {"ok": True}


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.refund = {"order_id": "A", "cents": 40}

    def guard(self, factory=Shop, **options):
        options = {"mode": "enforce", "session": "s", **options}
        return Guard(factory({"orders": {"A": {"total": 100, "refunded": 0}}}), **options)

    def send(self, guard, tool="refund_order", args=None, reply=None, **options):
        def execute():
            self.sent.append(tool)
            return reply or {"ok": True}
        return guard.invoke(tool, args or self.refund, execute, **options)

    def test_an_identical_applied_write_is_refused(self):
        guard = self.guard()
        self.assertEqual(self.send(guard, request_id="a"), {"ok": True})
        again = self.send(guard, request_id="b")
        self.assertIn("already applied", again["hint"])
        self.assertTrue(again["untouched"])
        self.assertEqual(self.send(guard, args={"order_id": "A", "cents": 41}), {"ok": True})
        self.assertEqual(len(self.sent), 2)
        self.send(guard, "look_up", {"order_id": "A"})
        self.assertEqual(self.send(guard, "look_up", {"order_id": "A"}), {"ok": True})

        guard = self.guard(allow_repeats=True)
        self.assertEqual([self.send(guard), self.send(guard)], [{"ok": True}] * 2)
        shadow = self.guard(mode="shadow")
        self.assertEqual([self.send(shadow), self.send(shadow)], [{"ok": True}] * 2)
        self.assertEqual([event["violation"] for event in shadow.events], [False, True])

    def test_the_documented_sandbox_works_as_written(self):
        text = (Path(__file__).resolve().parents[1] / "docs" / "guard.md").read_text(encoding="utf-8")
        namespace = {}
        exec(text.split("```python\nclass Shop")[1].split("```")[0].join(("class Shop", "")), namespace)
        guard = self.guard(namespace["Shop"])
        self.assertEqual(self.send(guard), {"ok": True})
        self.assertEqual(self.send(guard, args={"order_id": "A", "cents": 61})["hint"], "over the order total")

    def test_a_decline_is_settled_by_the_owner_and_reads_continue(self):
        for applied in (False, True):
            guard = self.guard()
            self.send(guard, reply={"error": "card_expired"}, request_id="a")
            self.assertEqual(self.send(guard, request_id="b")["error"], "reconciliation_required")
            self.assertEqual(self.send(guard, "look_up", {"order_id": "A"}), {"ok": True})
            with self.assertRaises(ValueError):
                guard.handoff()
            with self.assertRaises(TypeError):
                guard.reconcile({"ok": True})
            guard.reconcile(applied)
            self.assertEqual(guard.box.state["orders"]["A"]["refunded"], 40 if applied else 0)
            sent = len(self.sent)
            self.assertEqual(self.send(guard, request_id="b").get("error"), "policy_refused" if applied else None)
            self.assertEqual(len(self.sent), sent + (not applied))
            with self.assertRaises(ValueError):
                guard.reconcile(True)

    def test_a_write_cannot_pass_as_a_read_while_another_is_uncertain(self):
        class Unlisted(Shop):
            mutating = None

        class Wrong(Shop):
            mutating = set()

        for factory in (Unlisted, Wrong):
            guard = self.guard(factory)
            self.send(guard, reply={"error": "timeout"})
            sent = len(self.sent)
            self.assertEqual(self.send(guard, args={"order_id": "A", "cents": 1})["error"], "reconciliation_required")
            self.assertEqual(len(self.sent), sent)
        guard = self.guard(Unlisted)
        self.send(guard, reply={"error": "timeout"})
        self.assertEqual(self.send(guard, "look_up", {"order_id": "A"})["error"], "reconciliation_required")

    def test_sandbox_mistakes_are_visible_to_the_operator_only(self):
        class NoRules:
            tools, state, call = Shop.tools, {}, Shop.call

        with self.assertRaisesRegex(TypeError, "NoRules needs preconditions"):
            Guard(NoRules(), session="s")

        class Typo(Shop):
            def preconditions(self, name, args):
                return self.state["ordres"]

        guard = self.guard(Typo)
        self.assertNotIn("ordres", str(self.send(guard)))
        self.assertEqual(guard.events[-1]["failure"], "KeyError: 'ordres'")
        self.assertEqual(self.sent, [])

    def test_attempted_exposure_honors_the_unit_and_counts_what_it_cannot_price(self):
        for args, cents, unpriced in (({"amount": 40}, 4000, 0), ({"amount": 4000, "unit": "USD.cent"}, 4000, 0),
                                      ({"amount": 40, "currency": "EUR"}, 0, 1), ({"cents": 4000}, 0, 1),
                                      ({"amount": 4000, "unit": "EUR.cent"}, 0, 1)):
            with self.subTest(args):
                guard = self.guard(mode="shadow")
                self.send(guard, args={"order_id": "A", "cents": 500, **args})
                out = report([guard])
                self.assertEqual((out["violations"], out["attempted_usd_cents"], out["unpriced_violations"]),
                                 (1, cents, unpriced))
