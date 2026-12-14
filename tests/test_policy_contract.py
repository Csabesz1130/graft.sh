"""Dependency-free policy parsing, canonical commitments, explanations and command tests."""

import copy
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from graft import cli, policy

FILE = Path(__file__).resolve().parents[1] / "examples/refund-policy.json"


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.data = policy.read_policy(FILE)
        self.model = policy.compile_policy(self.data)

    def test_strict_data(self):
        for raw in ('{"x":1,"x":2}', '{"amount":1.0}', '{"amount":1e4}', "NaN", "Infinity", "0" * 262145):
            with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                policy.parse_policy(raw)
        for part in ({"limit": True}, {"extra": "x"}, {"unit": "cent"}, {"version": 0}):
            with self.assertRaises(ValueError):
                policy.compile_policy({**self.data, **part})

    def test_key_order_and_whitespace(self):
        data = policy.parse_policy(json.dumps(dict(reversed(list(self.data.items()))), indent=2))
        self.assertEqual(self.model.sha256, policy.compile_policy(data).sha256)

    def test_unsatisfied_cycle_and_alternative_producers(self):
        data = copy.deepcopy(self.data)
        first = data["rules"]["refund"]
        first["requires"] = ["check"]
        data["rules"]["verify"] = {**first, "fulfills": "check", "requires": ["cash_refund"]}
        with self.assertRaisesRegex(ValueError, "cycle"):
            policy.compile_policy(data)
        data["rules"]["alternate"] = {**first, "fulfills": "check", "requires": ["external"]}
        self.assertEqual(len(policy.compile_policy(data).rules), 3)

    def test_unknown_and_redundant_rules(self):
        for change in (
            {"minimum": 20001}, {"requires": ["x", "x"]}, {"requires": ["cash_refund"]},
            {"facts": {"paid": 1}}, {"review": "yes"}, {"unknown": {}}, {"maximum": -1},
        ):
            data = copy.deepcopy(self.data)
            data["rules"]["refund"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                policy.compile_policy(data)

    def test_diff_and_migration(self):
        changed = policy.migrate(self.data, {"window_seconds": 200})
        self.assertEqual(changed["diff"]["changes"], {"window": [2592000, 200]})
        self.assertTrue(changed["diff"]["migration_required"])
        self.assertTrue(changed["diff"]["version_increased"])
        self.assertEqual(self.data["version"], 1)
        self.assertEqual(policy.analyze(changed["candidate"], reference=self.data)["checks"][0]["excess"], 1)

    def test_integer_counterexample_and_control(self):
        self.assertEqual(policy.counterexample(self.model, "refund")["result"], "unsat")
        self.assertEqual(policy.counterexample(self.model, "refund", mutant="per_call")["amounts"], [5001, 20000])

    def test_cli_validate_explain_and_diff(self):
        for args, expected in (
            (["policy", "validate", str(FILE)], self.model.sha256),
            (["explain", str(FILE)], "approval above 15000"),
            (["policy", "diff", str(FILE), str(FILE)], '"changes": {}'),
        ):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(args), 0)
            self.assertIn(expected, out.getvalue())

    def test_cli_rejects_bad_tool_and_solver_bound(self):
        for extra in (["missing"], ["refund", "--max-calls", "3"]):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["policy", "witness", str(FILE), *extra]), 2)
