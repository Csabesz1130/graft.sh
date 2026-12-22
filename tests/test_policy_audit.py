import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from graft import cli
from graft.audit import audit
from graft.episodes import sandbox_class

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "billing-policy"
SPEC = "sandbox.py:BillingDesk"


class PolicyAudit(unittest.TestCase):
    def test_stricter_checks_are_separate_from_the_historical_sandbox(self):
        plan = sandbox_class("audit.py:Plan", EXAMPLE)
        original = sandbox_class(SPEC, EXAMPLE.parent / "saas-billing-ops")
        strict = sandbox_class(SPEC, EXAMPLE)
        self.assertFalse(hasattr(strict, "open_remedy"))
        self.assertFalse(hasattr(original, "open_remedy"))
        report = audit(plan, original, 20)
        self.assertTrue({"unallocated_credit", "currency", "invalid_cents",
                         "unsupported_timestamp"} <= report["violations"].keys())
        self.assertEqual(audit(plan, strict, 20)["violations"], {})

    def test_cost_free_boundaries_and_negative_control(self):
        plan = sandbox_class("audit.py:Plan", EXAMPLE)
        base = sandbox_class(SPEC, EXAMPLE)
        report = audit(plan, base, 500)
        self.assertEqual(report["violations"], {})
        self.assertEqual(set(report["lengths"]), set(range(1, 6)))
        self.assertEqual(report["llm_usd"], 0)

        class Broken(base):
            def preconditions(self, name, args):
                return None

        defects = audit(plan, Broken, 100)["witnesses"]
        self.assertTrue({"cash_only", "no_partial_above_cap", "unallocated_credit"} <= defects.keys())
        self.assertEqual(len(defects["cumulative_cap"]["calls"]), 2)

    def test_errors_are_never_counted_as_successful_calls(self):
        plan = sandbox_class("audit.py:Plan", EXAMPLE)
        base = sandbox_class(SPEC, EXAMPLE)

        class Invalid(base):
            def preconditions(self, name, args):
                raise ValueError("configuration")

        class Dirty(base):
            def preconditions(self, name, args):
                self.state["given_cents"] += 1

        class Rewrite(base):
            def preconditions(self, name, args):
                args["amount"] = 42

        class DirtyRefusal(base):
            def preconditions(self, name, args):
                self.state["ticket_status"] = "resolved"
                return "denied"

        for factory, defect in ((Invalid, "invalid_state"), (Dirty, "precondition_mutated_state"),
                                (Rewrite, "precondition_mutated_arguments"),
                                (DirtyRefusal, "precondition_mutated_state")):
            result = audit(plan, factory, 20)
            self.assertEqual(result["accepted"], 0)
            self.assertEqual(result["errors"], 20)
            self.assertEqual(result["violations"], {defect: 20})


class PolicyCommands(unittest.TestCase):
    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(map(str, args)))
        return status, out.getvalue(), err.getvalue()

    def test_a_rule_without_an_obligation_is_valid_with_a_warning(self):
        source = EXAMPLE.parent / "refund-policy.json"
        status, out, _ = self.invoke("policy", "validate", source)
        self.assertEqual((status, json.loads(out)["warnings"]), (0, []))
        self.assertNotIn("new business key", self.invoke("explain", source)[1])
        data = json.loads(source.read_bytes())
        del data["rules"]["refund"]["fulfills"]
        with tempfile.TemporaryDirectory() as work:
            loose = Path(work) / "policy.json"
            loose.write_text(json.dumps(data))
            status, out, _ = self.invoke("policy", "validate", loose)
            self.assertEqual((status, json.loads(out)["valid"]), (0, True))
            warning, = json.loads(out)["warnings"]
            self.assertIn("refund has no `fulfills`", warning)
            self.assertIn("A repeat under a new business key", self.invoke("explain", loose)[1])

    def test_a_shipped_scenario_and_a_readable_shape_error(self):
        policy, scenario = EXAMPLE.parent / "refund-policy.json", EXAMPLE.parent / "refund-scenario.json"
        args = "explain", policy, "--tool", "refund", "--scenario"
        status, out, _ = self.invoke(*args, scenario)
        self.assertEqual((status, json.loads(out)["hypothetical_outcome"]), (0, "confirmed"))
        data = json.loads(scenario.read_bytes())
        del data["used"]
        with tempfile.TemporaryDirectory() as work:
            wrong = Path(work) / "scenario.json"
            wrong.write_text(json.dumps({**data, "ammount": 1}))
            status, _, err = self.invoke(*args, wrong)
        self.assertEqual(status, 2)
        self.assertIn("missing used. unknown ammount", err)

    def test_a_missing_solver_names_a_command_that_works(self):
        with patch.dict(sys.modules, {"z3": None}):
            status, _, err = self.invoke("policy", "verify", EXAMPLE.parent / "policy-lab.json", "--max-calls", "2")
        self.assertEqual(status, 2)
        self.assertIn("'.[policy,smt]'", err)

    def test_doctor_keeps_json_on_stdout_and_says_ready_on_stderr(self):
        with patch("graft.preflight.importlib.util.find_spec", side_effect=lambda name: name != "z3" or None):
            status, out, err = self.invoke("doctor")
        self.assertEqual(status, 0)
        self.assertIs(json.loads(out)["allowed"], True)
        self.assertEqual(err, "Ready. Optional modules not installed: z3\n")
