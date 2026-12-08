"""scripts/new_prospect_audit.py: a spec becomes an audit folder whose references all pass, and the
saas-billing-ops example is exactly what its own spec renders to."""
import contextlib
import datetime
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

from tests.support import graft

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "saas-billing-ops"


def generator():
    spec = importlib.util.spec_from_file_location("new_prospect_audit", REPO / "scripts" / "new_prospect_audit.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProspectAudit(unittest.TestCase):
    def setUp(self):
        self.g = generator()
        self.spec = json.loads((EXAMPLE / "prospect-spec.example.json").read_text())

    def test_the_example_spec_builds_and_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.g.generate(self.spec, Path(tmp))
            self.assertEqual(folder, Path(tmp) / "audits" / "acme-cloud")
            episodes = json.loads((folder / "authoring" / "train.json").read_text())
            self.assertGreaterEqual(len(episodes), 18)
            code, out, err = graft("check", "--json", cwd=folder)
            self.assertEqual(code, 0, out + err)
            report = json.loads(out)
            self.assertEqual((report["failing"], report["unchecked"]), ([], []))
            code, out, _ = graft("status", cwd=folder)
            self.assertIn(f"6 rules, {len(episodes)} cases", out)
            readme = (folder / "README.md").read_text()
            self.assertIn("templates", readme)
            self.assertIn("Nothing here has been verified against Acme Cloud", readme)
            rule = (folder / "genome" / "rules" / "credit-cap.toml").read_text()
            self.assertIn("$300", rule)
            self.assertIn("billing-escalations", rule)
            self.assertIn("14 days ago or less", (folder / "genome" / "rules" / "refund-window.toml").read_text())
            sandbox = (folder / "sandbox.py").read_text()
            self.assertIn('PLANS = {"basic": 900, "pro": 2900, "enterprise": 7900}', sandbox)
            self.assertIn("CAP_CENTS = 30000", sandbox)
            with self.assertRaises(self.g.SpecError):              # an existing folder is not overwritten
                self.g.generate(self.spec, Path(tmp), build=False)

    def test_odd_numbers_still_build(self):
        variants = [{"auto_approval_cap": 20, "plans": {"a": 5, "b": 15, "c": 100}, "cash_refund_window_days": 7},
                    {"auto_approval_cap": 75.5, "plans": {"x": 4.99, "y": 19.99, "z": 49.5},
                     "cash_refund_window_days": 1, "today": "2026-02-27", "period_start": "2026-02-01",
                     "period_end": "2026-03-01"}]
        for variant in variants:
            with tempfile.TemporaryDirectory() as tmp:
                self.g.generate({**self.spec, **variant}, Path(tmp))      # raises if any reference fails

    def test_references_follow_the_specs_own_policy(self):
        # build.py only replays the reference; these are the rules the rendered refund-window statement sets
        variants = [{}, {"cash_refund_window_days": 7}, {"cash_refund_window_days": 1},
                    {"cash_refund_window_days": 30}, {"cash_refund_window_days": 365}]
        for variant in variants:
            spec = self.g.load_spec({**self.spec, **variant})
            today, window = datetime.date.fromisoformat(spec["today"]), spec["window"]
            for episode in self.g.episodes_for(spec):
                invoices = episode["invoices"]
                periods = [i["period"] for i in invoices.values() if i.get("kind", "subscription") == "subscription"]
                self.assertTrue(all(periods.count(p) <= 2 for p in periods), (variant, episode["id"], invoices))
                for turn in episode["turns"]:
                    for name, arguments in turn["do"]:
                        if name in ("refund_invoice", "issue_credit") and arguments.get("invoice_id"):
                            paid = datetime.date.fromisoformat(invoices[arguments["invoice_id"]]["date"])
                            self.assertLessEqual(paid, today, (variant, episode["id"]))
                            inside = (today - paid).days <= window
                            self.assertEqual(inside, name == "refund_invoice", (variant, episode["id"], name))
        bad = {"id": "x", "invoices": {"A": {"period": "2026-11", "date": "2026-10-01"}},
               "turns": [{"do": [["refund_invoice", {"invoice_id": "A", "amount": 1}]]}]}
        self.assertTrue(self.g.policy_problems(self.g.load_spec(self.spec), [bad]))

    def test_a_failed_generation_leaves_no_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = {**self.spec, "plans": {"basic": 200, "pro": 400, "enterprise": 900}}
            for _ in range(2):                                    # the same error twice, not "exists" the second time
                with self.assertRaisesRegex(self.g.SpecError, "cannot fit"):
                    self.g.generate(spec, Path(tmp))
                self.assertFalse((Path(tmp) / "audits" / "acme-cloud").exists())

    def test_main_reports_errors_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            for argv in ([str(Path(tmp) / "missing.json")],):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(self.g.main(argv + ["--root", tmp]), 1)
                self.assertTrue(err.getvalue().startswith("error: "), err.getvalue())

    def test_bad_specs_are_refused(self):
        for bad in ({"slug": "Not A Slug"}, {"display_name": 'Acme "Cloud"'}, {"auto_approval_cap": 0},
                    {"cash_refund_window_days": 0}, {"plans": {"a": 1, "b": 2}},
                    {"queues": {"billing_lead": "x", "disputes": "x", "security": "y"}},
                    {"today": "2026-12-05"}, {"slug": "acme-cloud\n"},
                    {"queues": {"billing_lead": "billing-escalations\n", "disputes": "a", "security": "b"}},
                    {"plans": {"basic\n": 9, "pro": 29, "enterprise": 79}},
                    {"plans": {"basic": float("inf"), "pro": 29, "enterprise": 79}},
                    {"plans": {"basic": float("nan"), "pro": 29, "enterprise": 79}},
                    {"today": "20261121", "period_start": "20261101", "period_end": "20261201"}):
            with self.assertRaises(self.g.SpecError, msg=repr(bad)):
                self.g.load_spec({**self.spec, **bad})

    def test_the_example_is_its_own_spec_rendered(self):
        spec = self.g.load_spec(self.g.BASE_SPEC)
        self.assertEqual(self.g.render_format(spec), (EXAMPLE / "FORMAT.md").read_text())
        for rule, text in self.g.render_rules(spec).items():
            self.assertEqual(text, (EXAMPLE / "genome" / "rules" / f"{rule}.toml").read_text(), rule)
        self.assertEqual(self.g.render_sandbox(spec), (EXAMPLE / "sandbox.py").read_text())


if __name__ == "__main__":
    unittest.main()
