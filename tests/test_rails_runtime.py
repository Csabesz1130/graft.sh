"""The core can enforce approved rails without importing the compiler or any third-party packages."""
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from examples.rails.demo import APPROVED, PATH, decisions, snapshot
from graft.rail_policy import RailError, digest, parse_json
from graft.rails import BillingRails
from tests.support import graft

ROOT = Path(__file__).resolve().parents[1]


class RuntimeTest(unittest.TestCase):
    def test_decisions_from_pinned_artifact(self):
        results = [r["decision"] for r in decisions()]
        self.assertEqual([r["code"] for r in results],
                         ["cash-first", "pass", "pass", "whole-remedy", "outstanding-action", "pass", "dispute"])
        self.assertEqual(results[3]["next_action"], "billing-lead")
        self.assertEqual(results[4]["next_action"], "refund_invoice")
        self.assertEqual(results[0]["source_lines"], (3,))
        self.assertEqual(results[3]["source_lines"], (5,))

    def test_changed_rule_file_cannot_reuse_approval(self):
        pack = json.loads(PATH.read_text())
        self.assertEqual(digest(pack), APPROVED)
        pack["cap_cents"] += 1
        with self.assertRaises(RailError):
            BillingRails(json.dumps(pack), approved_digest=APPROVED)

    def test_strict_wire_types_and_cent_precision(self):
        rails = BillingRails(PATH.read_text(), approved_digest=APPROVED)
        row = json.loads(PATH.with_name("cash.json").read_text())
        for value in (True, 0, -1, 0.001, "30", float("inf")):
            with self.subTest(amount=value):
                result = rails.decide(row["state"], row["tool"], {**row["arguments"], "amount": value})
                self.assertEqual(result.code, "invalid-input")
        for malformed in ('{"amount":30,"amount":31}', '{"amount":1e-500}', '{"amount":30.0000000000000001}'):
            with self.assertRaises(RailError):
                parse_json(malformed)

    def test_check_rails_cli_requires_approval_and_rejects_unexpected_fields(self):
        argv = ["check-rails", str(PATH), "--approved-sha256"]
        for request, status, reason in (("cash", 0, "pass"), ("credit", 1, "cash-first")):
            code, out, err = graft(*argv, APPROVED, str(PATH.with_name(request + ".json")), cwd=ROOT)
            self.assertEqual(code, status, err)
            decision = json.loads(out)
            self.assertEqual(decision["code"], reason)
            self.assertEqual(decision["allowed"], status == 0)
        code, _, err = graft(*argv, "0" * 64, str(PATH.with_name("cash.json")), cwd=ROOT)
        self.assertEqual(code, 1)
        self.assertIn("unapproved", err)
        with tempfile.TemporaryDirectory() as work:
            bad = Path(work) / "injected.json"
            row = json.loads(PATH.with_name("cash.json").read_text())
            bad.write_text(json.dumps({**row, "approved_digest": APPROVED}))
            code, _, err = graft(*argv, APPROVED, str(bad), cwd=ROOT)
            self.assertEqual(code, 1)
            self.assertIn("expected exactly", err)

    def test_only_a_trusted_closure_caller_can_scope_the_checked_invoices(self):
        rails = BillingRails(PATH.read_text(), approved_digest=APPROVED)
        state = snapshot()
        call = {"reason_code": "no_action_needed"}
        self.assertFalse(rails.decide(state, "close_no_action", call).allowed)
        self.assertTrue(rails.decide(state, "close_no_action", call, closure_scope=set()).allowed)
        for bad in ({"misspelled"}, [], "inv-1"):
            result = rails.decide(state, "close_no_action", call, closure_scope=bad)
            self.assertEqual(result.code, "invalid-input")
        for key in ("scope", "closure_scope", "invoices"):
            result = rails.decide(state, "close_no_action", {**call, key: []})
            self.assertEqual(result.code, "invalid-input")
        payment = {"invoice_id": "inv-1", "amount": 30, "reason": "price"}
        self.assertEqual(rails.decide(state, "refund_invoice", payment, closure_scope=set()).code, "invalid-input")

    def test_unknown_billing_semantics_require_review(self):
        rails = BillingRails(PATH.read_text(), approved_digest=APPROVED)
        state = snapshot()
        state["invoices"]["inv-1"]["kind"] = "subscription-renewal"
        self.assertEqual(rails.decide(state, "close_no_action", {"reason_code": "no_action_needed"}).code,
                         "invalid-input")
        pack = json.loads(PATH.read_text())
        pack["tools"]["close_no_action"]["properties"]["reason_code"]["enum"].append("write_off_debt")
        with self.assertRaisesRegex(RailError, "supported billing reasons"):
            BillingRails(json.dumps(pack), approved_digest=digest(pack))

    def test_runtime_alone_with_isolated_interpreter(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        packages = project["tool"]["setuptools"]["packages"]
        included = packages["find"]["include"] if isinstance(packages, dict) else packages
        self.assertIn("graft", included)
        self.assertTrue(all(name in {"graft", "graft_samples"} or name.startswith("graft.") for name in included))
        self.assertEqual(project["project"]["dependencies"], [])
        code = """
import importlib.util, json, pathlib, sys
sys.path.insert(0,sys.argv[1])
assert importlib.util.find_spec("graft_pro") is None
from graft.rails import BillingRails
from graft.cli import main
rails = BillingRails(pathlib.Path(sys.argv[2]).read_text(), approved_digest=sys.argv[3])
case = json.load(sys.stdin)
assert rails.decide(case["state"], case["tool"], case["arguments"]).code == "cash-first"
request = pathlib.Path(sys.argv[2]).with_name("cash.json")
assert main(["check-rails", sys.argv[2], "--approved-sha256", sys.argv[3], str(request)]) == 0
"""
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "graft").symlink_to(ROOT / "graft", target_is_directory=True)
            run = subprocess.run([sys.executable, "-IBS", "-c", code, folder, str(PATH), APPROVED],
                                 text=True, cwd=folder, input=json.dumps(next(decisions())),
                                 capture_output=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["code"], "pass")
