"""Public CLI contracts exercised in both the minimal install and the trainer install."""

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import graft

ROOT = Path(__file__).resolve().parents[1]
BILLING = "examples/billing-policy"
FIXTURE = ROOT / "examples/end-to-end-zero-trust-receipt/fixture"


class CliTest(unittest.TestCase):
    def test_shadow(self):
        code, out, err = graft(
            "wrap", "--sandbox", BILLING + "/sandbox.py:BillingDesk", BILLING + "/shadow.jsonl", cwd=ROOT
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"sessions": 2, "calls": 3, "violations": 2, "attempted_usd_cents": 17500,
                                           "unpriced_violations": 0})

    def test_sandbox_mistakes_are_named(self):
        with tempfile.TemporaryDirectory() as work:
            box = Path(work) / "box.py"
            box.write_text("class NoRules:\n    tools = []\n    def __init__(self, state): self.state = state\n"
                           "    def call(self, name, args): return {}\n")
            log = Path(work) / "log.jsonl"
            log.write_text((ROOT / BILLING / "shadow.jsonl").read_text().replace('"invoices"', '"invoice"'))
            self.assertEqual(graft("wrap", "--sandbox", f"{box}:NoRules", str(log), cwd=ROOT),
                             (2, "", "error: NoRules needs preconditions, see docs/guard.md\n"))
            code, out, err = graft("wrap", "--sandbox", BILLING + "/sandbox.py:BillingDesk", str(log), cwd=ROOT)
        self.assertEqual((code, json.loads(out)["violations"]), (0, 3))
        self.assertIn("raised an exception on 1 call(s) to refund_invoice: ToolFailure: no invoice 'A'", err)

    def test_verify(self):
        for role, expected in (("reader", 1), ("writer", 0)):
            public = bytes.fromhex(json.loads((FIXTURE / "trust.json").read_bytes())[role])
            code, out, err = graft(
                "verify-receipt",
                str(FIXTURE / "action.json"),
                "--public-key",
                base64.b64encode(public).decode(),
                cwd=ROOT,
            )
            self.assertEqual(code, expected, err)
            self.assertEqual(json.loads(out)["valid"], role == "writer")

    def test_audit(self):
        code, out, err = graft("audit-policy", BILLING, "--count", "100", cwd=ROOT)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["violations"], {})

    def test_mcp_stdio(self):
        request = {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": "replace", "arguments": {"order": "A"}},
        }
        for name in ("proxy", "mcp-guard"):
            with patch("sys.stdin", [json.dumps(request), json.dumps({**request, "id": 2})]):
                code, out, err = graft(
                    name,
                    "--mode",
                    "enforce",
                    "--state",
                    str(FIXTURE / "account.json"),
                    "--sandbox",
                    "examples/ecommerce-chargeback-ops/sandbox.py:Sandbox",
                    cwd=ROOT,
                )
            self.assertEqual(code, 0, err)
            self.assertEqual([json.loads(line)["result"]["isError"] for line in out.splitlines()], [False, True])
