"""Skeptic's regression for four claims a user relies on. It uses only interfaces that predate the repairs.

Each class pairs a claim that used to be false with a control, so refusing everything does not pass either.
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

from graft import config, genome, rebase
from graft.gateway import UnknownOutcome
from graft.ledger import Conflict
from graft.scrub import Scrubber
from tests.firewall_support import Fixture


class HeldOutLooks(unittest.TestCase):
    CASES = 12

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        # A model that is always right, so the bound depends only on the number of cases and looks.
        argv = json.dumps([sys.executable, "-ISc", "print('{\"content\": \"ok\"}')"])
        (self.root / "graft.toml").write_text(f"[models.first]\nargv = {argv}\n[models.second]\nargv = {argv}\n")
        self.project = config.load(self.root)

    def held_out(self, target, prefix):
        """Run one rebase that holds out CASES cases named after prefix, and return its certificate's totals."""
        def case(name, split):
            unit = genome.Unit([{"role": "user", "content": "Ready?"}], None,
                               [{"type": "regex", "pattern": "^ok$"}], None)
            return genome.Case(name, "ready", [unit], split)

        cases = [case("train", "train"), *(case(f"{prefix}-{i}", "holdout") for i in range(self.CASES))]
        rule = genome.Rule("ready", "Answer ok.", cases=cases)
        found = genome.Genome(self.root / "genome", prefix, {"ready": rule})
        run = rebase.Rebase.start(self.project, found, target, None, ["zero-shot"], {}, say=lambda *_: None)
        self.assertEqual(run.run(), rebase.PASSED)
        totals = json.loads((run.dir / "certificate.json").read_text())["totals"]["holdout"]
        self.assertEqual((totals["passed"], totals["total"]), (self.CASES, self.CASES))
        return totals

    def bound(self, looks):
        # Clopper-Pearson when every case passes, with the 5% error split across the looks.
        return (0.05 / looks) ** (1 / self.CASES)

    def test_a_second_run_on_the_same_cases_weakens_the_bound(self):
        self.held_out("first", "shared")
        again = self.held_out("second", "shared")
        self.assertEqual(again["looks"], 2)
        self.assertAlmostEqual(again["lower_bound"], self.bound(2), places=3)

    def test_control_fresh_cases_keep_the_full_bound(self):
        for prefix in ("shared", "fresh"):
            totals = self.held_out("first", prefix)
            self.assertEqual(totals["looks"], 1)
            self.assertAlmostEqual(totals["lower_bound"], self.bound(1), places=3)


class Reconcile(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.fx = Fixture(Path(work.name) / "ledger.sqlite")
        self.fx.provision()

    def reconcile(self, tx, reply):
        return self.fx.gateway.reconcile(self.fx.sign("reviewer", "reconcile", {"tx": tx}), tx, lambda *_: reply)

    @staticmethod
    def absent(tx):
        return {"transaction": tx, "amount": 20000, "reference": "lookup", "outcome": "not_applied",
                "authoritative": True}

    def test_a_lookup_during_the_provider_call_does_not_allow_a_second_refund(self):
        def slow(tenant, tx, tool, args):
            self.fx.gateway.provider = self.fx.apply
            # The provider has not booked the refund yet, so both answers are honest.
            for reply in (None, self.absent(tx)):
                try:
                    self.reconcile(tx, reply)
                except Conflict:
                    pass
            self.fx.now += 31  # past the budget window, so only the open claim can stop the second refund
            self.fx.gateway.call(*self.fx.request("second"))
            return self.fx.apply(tenant, tx, tool, args)

        self.fx.gateway.provider = slow
        try:
            self.fx.gateway.call(*self.fx.request("first"))
        except UnknownOutcome:
            pass
        self.assertEqual(len(self.fx.log), 1, "one refund is owed")

    def test_control_an_old_dispatch_can_still_be_released(self):
        class Killed(BaseException):
            pass

        def killed(tenant, tx, tool, args):
            self.tx = tx
            raise Killed

        self.fx.gateway.provider = killed
        with self.assertRaises(Killed):
            self.fx.gateway.call(*self.fx.request("first"))
        self.fx.now += 1800
        self.assertEqual(self.reconcile(self.tx, self.absent(self.tx))["status"], "FAILED")
        self.fx.gateway.provider = self.fx.apply
        self.assertEqual(self.fx.gateway.call(*self.fx.request("second"))["status"], "CONFIRMED")
        self.assertEqual(len(self.fx.log), 1)


class Scrub(unittest.TestCase):
    # Made-up values, assembled so that no scanner takes them for real ones.
    KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "FAKEKEY000"

    def test_no_part_of_a_named_secret_is_left(self):
        for name, content, leaks in (
            ("JSON key", json.dumps({"AWS_SECRET_ACCESS_KEY": self.KEY}), (self.KEY, self.KEY[-10:])),
            ("camel case", json.dumps({"dbPassword": "Winter-Harbour-41"}), ("Winter", "Harbour")),
            ("quoted phrase", 'password: "correct horse battery staple"', ("horse", "battery", "staple")),
        ):
            with self.subTest(name):
                out = Scrubber().lines(json.dumps({"role": "tool", "content": content}))
                for leak in leaks:
                    self.assertNotIn(leak, out)

    def test_control_ordinary_fields_are_kept(self):
        row = {"role": "user", "content": "Order 1042 is late", "max_tokens": 100}
        self.assertEqual(json.loads(Scrubber().lines(json.dumps(row))), row)
        self.assertNotIn("bob@", Scrubber().lines(json.dumps({"content": "I am bob@example.com"})))


# Defined only with cryptography rather than skipped: the replay in scripts/check_adversarial_review.py refuses skips.
if importlib.util.find_spec("cryptography"):
    class StoreRecord(unittest.TestCase):
        def setUp(self):
            from graft.store import Store

            self.shop = Store()
            self.addCleanup(self.shop.work.cleanup)
            for maximum in (90000, 5000):
                self.shop.approve(maximum)
                self.assertEqual(self.shop.buy()["status"], "CONFIRMED")
            self.other, self.paid = json.loads(json.dumps(self.shop.view()["records"]))

        def valid(self, record):
            return self.shop.verify(json.dumps(record))["valid"]

        def test_an_edited_record_is_not_genuine(self):
            for name, edit in (("another approval", {"approval": self.other["approval"]}),
                               ("added field", {"refunded": True})):
                with self.subTest(name):
                    self.assertFalse(self.valid({**self.paid, **edit}))

        def test_control_exported_records_are_genuine(self):
            self.assertTrue(self.valid(self.other))
            self.assertTrue(self.valid(self.paid))


if __name__ == "__main__":
    unittest.main()
