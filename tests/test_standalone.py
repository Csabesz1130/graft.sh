"""Use only the public CLI and bundled, synthetic data from each revision under review."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path

from graft import cli

APPROVED = "baa16f94b67a6b7a6153b8f46ff6abf069b27582d080e083cc6c9c1cafa85488"


class Standalone(unittest.TestCase):
    def invoke(self, expected, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(list(map(str, args)))
        self.assertEqual(status, expected, stderr.getvalue() or stdout.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def setUp(self):
        self.assertIn("samples", cli.COMMANDS)
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(work))
        self.samples = Path("offline samples")
        self.invoke(0, "samples", self.samples)

    def test_existing_samples_are_never_overwritten(self):
        source = self.samples / "billing-policy" / "audit.py"
        self.assertTrue(source.is_file())
        source.write_bytes(b"# local edits\n")
        self.invoke(1, "samples", self.samples)
        self.assertEqual(source.read_bytes(), b"# local edits\n")

    def test_billing_audit_has_a_working_negative_control(self):
        args = ("audit-policy", self.samples / "billing-policy", "--count", "20")
        out, _ = self.invoke(0, *args)
        report = json.loads(out)
        self.assertEqual((report["sequences"], report["errors"], report["violations"]), (20, 0, {}))
        self.assertGreater(report["accepted"], 0)
        self.assertGreater(report["refused"], 0)
        out, _ = self.invoke(1, *args, "--sandbox", "../saas-billing-ops/sandbox.py:BillingDesk")
        control = json.loads(out)
        self.assertIn("invalid_cents", control["violations"])
        self.assertIn("unallocated_credit", control["violations"])

    def test_approval_is_pinned_and_decisions_depend_on_the_call(self):
        folder = self.samples / "rails"
        artifact = folder / "compiled.json"
        args = ("check-rails", artifact, "--approved-sha256", APPROVED)
        out, _ = self.invoke(0, *args, folder / "cash.json")
        self.assertIs(json.loads(out)["allowed"], True)
        out, _ = self.invoke(1, *args, folder / "credit.json")
        denied = json.loads(out)
        self.assertIs(denied["allowed"], False)
        self.assertEqual(denied["code"], "cash-first")
        rules = json.loads(artifact.read_bytes())
        rules["cap_cents"] += 1
        artifact.write_text(json.dumps(rules), encoding="utf-8")
        out, err = self.invoke(1, *args, folder / "cash.json")
        self.assertEqual(out, "")
        self.assertIn("unapproved", err)

    def test_replay_distinguishes_the_original_and_proposed_limits_offline(self):
        review = self.samples / "refund-review"
        base = self.samples / "policy-lab.json"
        for policy, status in ((review / "higher.json", 0), (base, 1)):
            out, _ = self.invoke(status, "policy", "replay", policy, review / "three-calls.json", "--reference", base)
            result = json.loads(out)
            self.assertEqual(result["reference_totals"], [5001, 15001, 25001])
            self.assertIs(result["breach_reproduced"], status == 0)

    def test_the_samples_protect_a_tool_and_try_a_policy(self):
        tool = self.samples / "protect-your-tool"
        self.assertEqual({path.name for path in tool.iterdir()}, {"app.py", "policy.json", "README.md"})
        out, _ = self.invoke(0, "policy", "validate", tool / "policy.json")
        self.assertEqual(json.loads(out)["warnings"], [])
        out, _ = self.invoke(0, "explain", self.samples / "refund-policy.json", "--tool", "refund",
                             "--scenario", self.samples / "refund-scenario.json")
        self.assertEqual(json.loads(out)["hypothetical_outcome"], "confirmed")
