import unittest

from graft.audit import audit
from graft.episodes import sandbox_class
from tests.test_saas_billing import EXAMPLE, SPEC


class PolicyAudit(unittest.TestCase):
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

        for factory, defect in ((Invalid, "invalid_state"), (Dirty, "precondition_mutated_state")):
            result = audit(plan, factory, 20)
            self.assertEqual(result["accepted"], 0)
            self.assertEqual(result["errors"], 20)
            self.assertEqual(result["violations"], {defect: 20})
