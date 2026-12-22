"""Two promises of the 0.10 release, tried from the outside.

A repeat under `resend_within` is one more request on the network, and must not lead to a second payment.
A conflict report shows held-out results, so the bound of a run continued after it must allow for that look.
"""

import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from graft import cli
from graft.protect import protect

HOUR = 3600
TWO_MINUTES = 120


class Killed(BaseException):
    """The worker process ended here."""


class Provider:
    """Pays once per idempotency key when a request arrives. The network can lose a request or delay it."""

    def __init__(self):
        self.requests, self.travelling, self.payments, self.network = [], [], {}, "up"

    def refund(self, order, amount, key):
        self.requests.append(key)
        if self.network == "up":
            return self.arrive(order, amount, key)
        if self.network == "slow":
            self.travelling.append((order, amount, key))
        if self.network == "killed":        # paid, but the worker dies before it records the reply
            self.arrive(order, amount, key)
            raise Killed
        raise TimeoutError("no reply")

    def arrive(self, order, amount, key):
        reference = self.payments.setdefault(key, f"re_{len(self.payments) + 1}")
        return {"outcome": "confirmed", "reference": reference, "amount": amount}

    def deliver(self):
        while self.travelling:
            self.arrive(*self.travelling.pop())

    def find(self, item):
        """The owner's lookup: what the provider knows about this key right now."""
        if reference := self.payments.get(item["idempotency_key"]):
            return {"outcome": "confirmed", "reference": reference, "amount": item["amount"]}
        return {"outcome": "declined", "reference": "no_record"}


class ResendRegression(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.now, self.provider = Path(folder.name), 1_800_000_000, Provider()
        clock = patch("time.time", lambda: float(self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.CRITICAL)
        self.during_case = lambda: None

    def worker(self, version=1):
        """Start a worker with this version of the policy file, as a deployment would."""
        (self.root / "policy.json").write_text(json.dumps({
            "format": "graft-policy/1", "id": "refunds", "version": version, "unit": "USD.cent", "limit": 9000,
            "window_seconds": 0, "rules": {"refund": {"role": "support", "maximum": 5000}}}))

        def refund(order, amount, idempotency_key=""):
            return self.provider.refund(order, amount, idempotency_key)

        def case(args):
            self.during_case()
            return {}

        return protect(refund, policy=self.root / "policy.json", ledger=self.root / "ledger.sqlite", key="order",
                       amount="amount", account=lambda args: "shop", case=case, resend_within=HOUR)

    def lose_the_first_request(self):
        refund = self.worker()
        self.provider.network = "lost"
        self.assertEqual(refund("A-17", 4000)["reason"], "reconcile_before_retry")
        self.now += 600
        return refund

    def retry_if_failed(self, refund, settled):
        """The owner allows another attempt only for an action that graft recorded as FAILED."""
        self.provider.network = "up"
        if settled["status"] == "FAILED":
            refund.allow_retry("A-17")
            refund("A-17", 4000)
        return settled

    def reconcile_and_retry(self, refund, lookup):
        [settled] = refund.reconcile(lookup)
        return self.retry_if_failed(refund, settled)

    def test_a_repeat_on_its_way_is_not_paid_a_second_time(self):
        refund = self.lose_the_first_request()
        self.provider.network = "slow"
        refund("A-17", 4000)
        self.assertEqual(len(self.provider.travelling), 1)
        self.now += TWO_MINUTES - 1
        settled = self.reconcile_and_retry(refund, self.provider.find)
        self.provider.deliver()
        self.assertEqual(len(self.provider.payments), 1, "the order was refunded twice")
        self.assertEqual(settled["reason"], "reconcile_before_retry")
        # Control: a confirmation needs no waiting time.
        [settled] = refund.reconcile(self.provider.find)
        self.assertEqual((settled["status"], settled["reference"]), ("CONFIRMED", "re_1"))

    def test_a_repeat_sent_during_the_lookup_is_not_paid_a_second_time(self):
        refund = self.lose_the_first_request()

        def lookup(item):
            found = self.provider.find(item)
            self.provider.network = "slow"
            refund("A-17", 4000)        # the agent asks again before the answer is recorded
            return found

        self.reconcile_and_retry(refund, lookup)
        self.assertEqual(len(self.provider.travelling), 1)
        self.provider.deliver()
        self.assertEqual(len(self.provider.payments), 1, "the order was refunded twice")

    def test_a_lookup_from_before_a_repeat_settles_nothing(self):
        refund = self.lose_the_first_request()

        def slow_lookup(item):
            found = self.provider.find(item)
            self.provider.network = "slow"
            refund("A-17", 4000)
            self.provider.deliver()
            self.now += TWO_MINUTES + 1     # the repeat is no longer on its way when this old answer comes back
            return found

        self.reconcile_and_retry(refund, slow_lookup)
        self.assertEqual(len(self.provider.payments), 1, "the order was refunded twice")
        # Control: a lookup that starts after the repeat settles it.
        self.assertEqual([item["reference"] for item in refund.reconcile(self.provider.find)], ["re_1"])

    def test_control_a_slow_lookup_settles_when_nothing_was_repeated(self):
        refund = self.lose_the_first_request()

        def slow_lookup(item):
            self.now += TWO_MINUTES + 1
            return self.provider.find(item)

        self.assertEqual(self.reconcile_and_retry(refund, slow_lookup)["status"], "FAILED")
        self.assertEqual((len(self.provider.requests), len(self.provider.payments)), (2, 1))

    def refuse_the_first_request(self, meanwhile):
        """The provider refuses the first request after `meanwhile` has run. Returns the worker and its answer."""
        refund, arrive = self.worker(), self.provider.refund

        def refuse(order, amount, key):
            self.provider.refund = arrive
            meanwhile(refund)
            return {"outcome": "declined", "reference": "refused"}

        self.provider.refund = refuse
        return refund, self.retry_if_failed(refund, refund("A-17", 4000))

    def test_a_refusal_of_a_slow_first_request_settles_nothing_after_a_repeat(self):
        def repeat(refund):
            self.now += TWO_MINUTES + 1
            self.provider.network = "killed"
            with contextlib.suppress(Killed):
                refund("A-17", 4000)        # overtakes the first request, which is then refused as a duplicate

        refund, _ = self.refuse_the_first_request(repeat)
        self.assertEqual(len(self.provider.payments), 1, "the order was refunded twice")
        # Control: the owner's lookup finds the payment.
        self.assertEqual([item["reference"] for item in refund.reconcile(self.provider.find)], ["re_1"])

    def test_control_a_refusal_settles_when_nothing_was_repeated(self):
        def wait(refund):
            self.now += TWO_MINUTES + 1

        refund, answer = self.refuse_the_first_request(wait)
        self.assertEqual((answer["status"], answer["reference"]), ("FAILED", "refused"))
        self.assertEqual((len(self.provider.payments), refund("A-17", 4000)["status"]), (1, "CONFIRMED"))

    def test_control_a_lost_repeat_settles_after_two_minutes(self):
        refund = self.lose_the_first_request()
        refund("A-17", 4000)
        self.assertEqual(len(self.provider.requests), 2)
        self.now += TWO_MINUTES
        self.assertEqual(self.reconcile_and_retry(refund, self.provider.find)["status"], "FAILED")
        self.assertEqual(len(self.provider.payments), 1)
        self.assertEqual(refund("A-17", 4000)["status"], "CONFIRMED")

    def test_no_repeat_after_a_new_policy_version_starts_during_the_checks(self):
        refund = self.lose_the_first_request()
        self.provider.network = "up"

        def deploy():
            self.during_case = lambda: None
            self.worker(version=2)

        self.during_case = deploy
        answer = refund("A-17", 4000)
        self.assertEqual(len(self.provider.requests), 1, "sent again under a policy that is no longer in force")
        self.assertEqual(answer["reason"], "reconcile_before_retry")
        # Control: the owner can still settle it.
        self.assertEqual([item["status"] for item in refund.reconcile(self.provider.find)], ["FAILED"])

    def test_control_a_repeat_is_sent_while_the_policy_stays(self):
        refund, checks = self.lose_the_first_request(), []
        self.provider.network = "up"
        self.during_case = lambda: (checks.append(1), self.worker(version=1))
        answer = refund("A-17", 4000)
        self.assertEqual((answer["status"], len(checks)), ("CONFIRMED", 1))
        self.assertEqual((len(self.provider.requests), len(set(self.provider.requests))), (2, 1))


class HeldOutRegression(unittest.TestCase):
    """The model answers in euros until the prompt states the rule, so `zero-shot` fails and `prompt` passes."""

    MODEL = ("import json, sys\n"
             "told = 'in cents' in json.load(sys.stdin)['messages'][0]['content']\n"
             "print(json.dumps({'content': 'cents' if told else 'euros'}))\n")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(folder.name)
        for name in ("rules", "cases"):
            Path("genome", name).mkdir(parents=True)
        Path("graft.toml").write_text("[models.new]\nargv = "
                                      + json.dumps([sys.executable, "-I", "-S", "-c", self.MODEL]) + "\n")
        Path("genome/rules/unit.toml").write_text(
            'statement = "Amounts are in cents."\n[[verify]]\ntype = "equals"\nvalue = "cents"\n')
        Path("genome/cases/unit.jsonl").write_text("".join(json.dumps({
            "id": f"case-{n}", "split": "holdout" if n else "train", "reference": "cents",
            "messages": [{"role": "user", "content": f"Which unit has amount {n}?"}]}) + "\n" for n in range(4)))

    def rebase(self, *options):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.main(["rebase", *options])

    def bound(self):
        """The latest certificate's bound on held-out cases, and the looks it allows for."""
        latest = max(Path(".graft/grafts/new").glob("*/certificate.json"))
        held = json.loads(latest.read_text())["totals"]["holdout"]
        self.assertEqual((held["passed"], held["total"]), (3, 3))
        return held["lower_bound"], held["looks"]

    def test_a_conflict_report_is_a_look_for_the_run_that_continues(self):
        self.assertEqual(self.rebase("--target", "new", "--ladder", "zero-shot"), 1)
        [report] = Path(".graft/grafts/new").glob("*/REPORT.md")
        self.assertIn("case-1", report.read_text())      # a held-out case, named to whoever continues
        self.assertEqual(self.rebase("--continue", "--ladder", "zero-shot,prompt"), 0)
        continued = self.bound()
        # Whoever drops the run and starts another has read the same report, and gets the bound for two looks.
        self.assertEqual(continued[1], 2, "the bound ignores the report that was read before --continue")
        self.assertEqual(continued, self.bound_of_a_new_run_after_the_same_report())

    def bound_of_a_new_run_after_the_same_report(self):
        self.setUp()        # the same project once more, in a folder of its own
        self.rebase("--target", "new", "--ladder", "zero-shot")
        self.rebase("--abort")
        self.assertEqual(self.rebase("--target", "new", "--ladder", "zero-shot,prompt"), 0)
        return self.bound()

    def test_control_without_a_report_the_bound_allows_for_one_look(self):
        self.assertEqual(self.rebase("--target", "new", "--ladder", "zero-shot,prompt"), 0)
        first = self.bound()
        self.assertEqual(first[1], 1)
        self.assertLess(self.bound_of_a_new_run_after_the_same_report()[0], first[0])


if __name__ == "__main__":
    unittest.main()
