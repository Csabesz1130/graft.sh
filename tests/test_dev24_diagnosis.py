import unittest

from scripts.dev24_diagnosis import compare


class MatchedDevelopment(unittest.TestCase):
    def test_matched_development_only(self):
        result = compare()
        self.assertEqual(result["inkling"]["resolved"], 17)
        self.assertEqual(result["mini"]["resolved"], 21)
        self.assertEqual(result["inkling"]["deferred"], 0)
        self.assertEqual(result["mini"]["deferred"], 2)
        self.assertEqual(result["inkling"]["symptoms"], {
            "missing_escalation": 3,
            "missing_subscription_change": 2,
            "tool_round_limit": 2,
        })
        self.assertEqual(result["mini"]["symptoms"], {"tool_round_limit": 1})
        self.assertEqual(result["both_resolved"], 14)
        self.assertEqual(result["neither_resolved"], 0)
        self.assertAlmostEqual(result["paired_two_sided_p"], 0.34375)
