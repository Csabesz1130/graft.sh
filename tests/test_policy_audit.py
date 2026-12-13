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
