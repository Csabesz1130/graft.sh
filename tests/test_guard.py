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
            {"sessions": 1, "calls": 2, "violations": 1, "attempted_usd_cents": 10000},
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
