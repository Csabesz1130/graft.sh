"""scripts/new_prospect_audit.py: a spec becomes an audit folder whose references all pass, and the
saas-billing-ops example is exactly what its own spec renders to."""
import importlib.util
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

    def test_bad_specs_are_refused(self):
        for bad in ({"slug": "Not A Slug"}, {"display_name": 'Acme "Cloud"'}, {"auto_approval_cap": 0},
                    {"cash_refund_window_days": 0}, {"plans": {"a": 1, "b": 2}},
                    {"queues": {"billing_lead": "x", "disputes": "x", "security": "y"}},
                    {"today": "2026-12-05"}):
            with self.assertRaises(self.g.SpecError, msg=json.dumps(bad)):
                self.g.load_spec({**self.spec, **bad})

    def test_the_example_is_its_own_spec_rendered(self):
        spec = self.g.load_spec(self.g.BASE_SPEC)
        self.assertEqual(self.g.render_format(spec), (EXAMPLE / "FORMAT.md").read_text())
        for rule, text in self.g.render_rules(spec).items():
            self.assertEqual(text, (EXAMPLE / "genome" / "rules" / f"{rule}.toml").read_text(), rule)
        self.assertEqual(self.g.render_sandbox(spec), (EXAMPLE / "sandbox.py").read_text())


if __name__ == "__main__":
    unittest.main()
