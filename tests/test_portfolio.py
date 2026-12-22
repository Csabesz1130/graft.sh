"""Synthetic SQL races and ambiguous responses across the four registered packs."""

import importlib.util
import unittest

from graft import simulation
from graft.showcase import PACKS, isolated

PORTFOLIO = {
    "saas-stripe-billing": (25000, 20000, "USD.cent"),
    "infra-and-ai-budget-firewall": (2200000, 1200000, "USD.micro"),
    "klinova-clinical-admin": (1, 1, "count"),
    "targetgraph-steiner-research": (1000, 600, "count"),
}


def race_report(key):
    return key, dict(isolated(key, scenario="race"), mode="race")


def lost_reply_report(key):
    return key, dict(isolated(key, scenario="lost-reply"), mode="lost-reply")


class PortfolioTableTest(unittest.TestCase):
    def test_names_cover_the_portfolio(self):
        self.assertEqual(
            set(PORTFOLIO),
            {
                "saas-stripe-billing",
                "infra-and-ai-budget-firewall",
                "klinova-clinical-admin",
                "targetgraph-steiner-research",
            },
        )

    def test_economics_match_packs(self):
        for key, (limit, amount, unit) in PORTFOLIO.items():
            with self.subTest(portfolio=key):
                self.assertIn(key, PACKS)
                pack = PACKS[key]
                self.assertEqual((pack.limit, pack.amount, pack.unit), (limit, amount, unit))
                self.assertIn(pack.tool, pack.spec(key)["rules"])
                self.assertEqual(pack.spec(key)["limit"], limit)
                self.assertEqual(pack.spec(key)["unit"], unit)


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
class RacePortfolioTest(unittest.TestCase):
    def test_race_one_confirmed_one_denied(self):
        for key, (limit, amount, unit) in PORTFOLIO.items():
            with self.subTest(portfolio=key):
                scenario_key, report = race_report(key)
                self.assertEqual(scenario_key, key)
                self.assertEqual(report["mode"], "race")
                self.assertEqual(report["scenario"], key)
                self.assertTrue(simulation.check(report), "ledger or evidence check failed")

                outcomes = report["experiment"]["outcomes"]
                self.assertEqual(len(outcomes), 2)
                self.assertEqual(sorted(row["status"] for row in outcomes), ["CONFIRMED", "DENIED"])
                self.assertEqual(sum(row["status"] == "CONFIRMED" for row in outcomes), 1)
                denied = [row for row in outcomes if row["status"] == "DENIED"]
                self.assertEqual(len(denied), 1)
                self.assertIn(denied[0]["reason"], ("cumulative_limit", "approval_required"))
                self.assertEqual(len({row["tx"] for row in outcomes}), 2)

                self.assertEqual(report["dispatches"], 1)
                self.assertEqual(report["provider_records"], 1)
                self.assertEqual(report["exposure"]["used"], amount)
                self.assertEqual(report["policy"]["limit"], limit)
                self.assertEqual(report["policy"]["unit"], unit)
                self.assertTrue(report["evidence"]["valid"])
                receipts = report["evidence"]["receipts"]
                self.assertEqual(sum(row["body"]["status"] == "DISPATCHED" for row in receipts), 1)



@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
class LostReplyPortfolioTest(unittest.TestCase):
    def test_lost_reply_recovery(self):
        for key, (limit, amount, unit) in PORTFOLIO.items():
            with self.subTest(portfolio=key):
                scenario_key, report = lost_reply_report(key)
                self.assertEqual(scenario_key, key)
                self.assertEqual(report["mode"], "lost-reply")
                self.assertEqual(report["scenario"], key)
                self.assertTrue(simulation.check(report), "ledger or evidence check failed")

                experiment = report["experiment"]
                self.assertEqual(experiment["first"]["status"], "RECONCILIATION_REQUIRED")
                self.assertEqual(experiment["retry"]["status"], "RECONCILIATION_REQUIRED")
                self.assertTrue(experiment["retry"]["replay"])
                self.assertEqual(experiment["first"]["tx"], experiment["retry"]["tx"])
                self.assertEqual(experiment["lookup"]["tx"], experiment["first"]["tx"])
                self.assertEqual(experiment["lookup"]["status"], "CONFIRMED")
                self.assertEqual(experiment["attempted_close"]["status"], "BLOCKED")
                self.assertEqual(experiment["closure"]["status"], "closed")
                self.assertEqual(experiment["held_before_retry"], amount)

                self.assertEqual(report["dispatches"], 1)
                self.assertEqual(report["provider_records"], 1)
                self.assertEqual(report["exposure"]["used"], amount)
                self.assertEqual(report["policy"]["limit"], limit)
                self.assertEqual(report["policy"]["unit"], unit)
                self.assertEqual(
                    [row["body"]["status"] for row in report["evidence"]["receipts"]],
                    ["DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED", "CONFIRMED"],
                )



@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
class ReportCheckTest(unittest.TestCase):
    def test_check_rejects_a_tampered_dispatch_count(self):
        _key, report = race_report("saas-stripe-billing")
        self.assertTrue(simulation.check(report))
        report["dispatches"] += 1
        self.assertFalse(simulation.check(report))

    def test_unknown_scenario_is_rejected(self):
        with self.assertRaises(ValueError):
            isolated("billing", scenario="bogus")

    def test_fault_scenarios_reject_a_custom_policy(self):
        spec = PACKS["billing"].spec("billing")
        with self.assertRaises(ValueError):
            isolated("billing", spec, scenario="race")


if __name__ == "__main__":
    unittest.main()
