import unittest
from pathlib import Path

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
