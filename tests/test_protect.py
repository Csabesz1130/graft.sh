"""One plain function behind the gateway, across redelivery, restart, lost replies and concurrent workers."""

import asyncio
import functools
import importlib.util
import inspect
import io
import json
import logging
import multiprocessing
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import typing
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from graft import cli
from graft.ledger import IN_FLIGHT_SECONDS, Conflict, Ledger
from graft.protect import TENANT, _Protected, protect

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "protect-your-tool"
RULE = {"role": "support", "maximum": 5000}
POLICY = {"format": "graft-policy/1", "id": "refunds", "version": 1, "unit": "USD.cent", "limit": 9000,
          "window_seconds": 0, "rules": {"refund": RULE}}


def start_together(root, gate, rounds):
    """What each worker of a pre-forking server does when it imports the module with the tool."""
    def refund(order, amount):
        return {"outcome": "confirmed", "reference": "re_1", "amount": amount}

    root = Path(root)
    for number in range(rounds):
        gate.wait(30)
        protect(refund, policy=root / "policy.json", ledger=root / f"{number}.sqlite", keys=root / f"keys-{number}",
                key="order", amount="amount", account="order")


class Protect(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sent, self.skipped, real = [], 0, time.time
        self.enterContext(patch("time.time", lambda: real() + self.skipped))
        self.answer = lambda amount: {"outcome": "confirmed", "reference": "re_1", "amount": amount}
        self.write(RULE)

    def write(self, rule, **changes):
        (self.root / "policy.json").write_text(json.dumps({**POLICY, **changes, "rules": {"refund": rule}}))

    def start(self, **options):
        """A new protected function on the same files, as a restarted process would create."""
        def refund(order: str, amount: int, request_id: str = "", idempotency_key: str = "") -> dict:
            """Refund an order."""
            self.sent.append((order, amount, idempotency_key))
            return self.answer(amount)

        self.raw = refund
        return protect(refund, **{
            "policy": self.root / "policy.json", "ledger": self.root / "ledger.sqlite", "key": "order",
            "amount": "amount", "account": lambda args: "shop", "ignore": ("request_id",), **options,
        })

    def lose(self, amount):
        raise TimeoutError

    def check(self, result, status, reason=""):
        self.assertEqual((result["status"], result["reason"]), (status, reason))

    def test_redelivery_returns_the_recorded_outcome(self):
        refund = self.start()
        first = refund("A", 4000, request_id="r1")
        self.check(first, "CONFIRMED")
        self.assertEqual((first["reference"], first["replay"]), ("re_1", False))
        for again in (refund("A", 4000, request_id="r1"), refund(order="A", amount=4000, request_id="r2"),
                      self.start()("A", 4000, idempotency_key="chosen by the caller")):
            self.assertEqual(again, {**first, "replay": True})
        self.assertEqual(len(self.sent), 1)

    def test_one_key_never_covers_two_actions(self):
        refund = self.start()
        refund("A", 4000)
        self.check(refund("A", 3999), "DENIED", "key_already_bound")
        self.check(self.start()("A", 3999), "DENIED", "key_already_bound")
        self.assertEqual(len(self.sent), 1)

    def test_the_policy_and_its_cap_are_enforced_across_keys(self):
        refund = self.start()
        self.check(refund("A", 5001), "DENIED", "amount_out_of_range")
        self.check(refund("B", 5000), "CONFIRMED")
        self.check(refund("C", 4001), "DENIED", "cumulative_limit")
        self.assertEqual(len(self.sent), 1)

    def test_the_provider_gets_one_stable_idempotency_key(self):
        self.start()("A", 4000, idempotency_key="from the model")
        sent = self.sent[0][2]
        self.assertRegex(sent, "^[0-9a-f]{32}$")
        (self.root / "ledger.sqlite").unlink()
        self.start()("A", 4000)
        self.start()("B", 4000)
        self.assertEqual(self.sent[1][2], sent)
        self.assertNotEqual(self.sent[2][2], sent)

        def refund(idempotency_key, order, amount):
            self.sent.append(idempotency_key)
            return self.answer(amount)

        options = dict(policy=self.root / "policy.json", ledger=self.root / "ledger.sqlite", key="order",
                       amount="amount", account=lambda args: "other")
        self.check(protect(refund, **options)(order="C", amount=1), "CONFIRMED")
        self.assertRegex(self.sent[-1], "^[0-9a-f]{32}$")

        def refund(order, amount):
            return self.answer(amount)

        self.check(protect(refund, **options)("D", 1), "CONFIRMED")

    def test_an_unknown_outcome_blocks_until_the_owner_looks_it_up(self):
        for number, answer in enumerate((self.lose, lambda n: None, lambda n: {"error": "timeout"},
                                         lambda n: {"outcome": "confirmed", "reference": "x"},
                                         lambda n: {"outcome": "confirmed", "reference": "x", "amount": n + 1})):
            with self.subTest(number):
                self.answer, key = answer, f"order-{number}"
                refund, before = self.start(), len(self.sent)
                with self.assertLogs("graft.protect", "WARNING"):
                    self.check(refund(key, 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
                self.check(self.start()(key, 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
                self.assertEqual(len(self.sent), before + 1)

                refund = self.start()
                item, = [item for item in refund.unresolved() if item["key"] == key]
                self.assertEqual((item["amount"], item["unit"], item["account"], item["idempotency_key"]),
                                 (100, "USD.cent", "shop", self.sent[-1][2]))
                with self.assertLogs("graft.protect", "WARNING"):
                    still, = refund.reconcile(lambda item: None, key=key)
                self.check(still, "RECONCILIATION_REQUIRED", "reconcile_before_retry")
                look_up = Mock(return_value={"outcome": "confirmed", "reference": "found", "amount": 100})
                done, = refund.reconcile(look_up, key=key)
                look_up.assert_called_once_with(item)
                self.check(done, "CONFIRMED")
                self.assertEqual(refund(key, 100)["reference"], "found")
                self.assertEqual(len(self.sent), before + 1)
        self.assertEqual(self.start().unresolved(), [])

    def test_a_crash_during_the_call_is_not_settled_as_failed_while_it_may_be_in_flight(self):
        def crash(amount):
            raise KeyboardInterrupt

        self.answer = crash
        with self.assertRaises(KeyboardInterrupt):
            self.start()("A", 100)
        refund = self.start()
        self.check(refund("A", 100), "DISPATCHED", "reconcile_before_retry")
        with self.assertLogs("graft.protect", "WARNING"):
            result, = refund.reconcile(lambda item: {"outcome": "declined", "reference": "no record"})
        self.check(result, "DISPATCHED", "reconcile_before_retry")
        result, = refund.reconcile(lambda item: {"outcome": "confirmed", "reference": "re_9", "amount": 100})
        self.check(result, "CONFIRMED")
        self.assertEqual(len(self.sent), 1)

    def test_a_timeout_cannot_be_settled_as_failed_while_the_request_may_arrive(self):
        self.answer = self.lose
        refund = self.start()

        def absent(item):
            return {"outcome": "declined", "reference": "no record"}

        with self.assertLogs("graft.protect", "WARNING"):
            refund("A", 100)
            self.check(*refund.reconcile(absent), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        with self.assertRaises(Conflict):
            refund.allow_retry("A")
        self.skipped = IN_FLIGHT_SECONDS
        self.check(*refund.reconcile(absent), "FAILED")

    def test_a_reply_that_is_not_a_firm_decline_stays_unknown(self):
        for number, reply in enumerate((
            {"outcome": "not_applied", "authoritative": False, "reference": "timeout"},
            {"outcome": "not_applied", "reference": "timeout"},
            {"outcome": "declined", "authoritative": False, "reference": "timeout"},
        )):
            self.answer = lambda amount, reply=reply: {**reply, "amount": amount}
            with self.subTest(reply), self.assertLogs("graft.protect", "WARNING"):
                self.check(self.start()(f"order-{number}", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")

    def outlive(self, during):
        """The first call returns confirmed, but only after the operator gave up on it and `during` ran."""
        refund = self.start()

        def slow(amount):
            self.answer = lambda n: {"outcome": "confirmed", "reference": "re_2", "amount": n}
            self.skipped = IN_FLIGHT_SECONDS
            self.check(*refund.reconcile(lambda item: {"outcome": "declined", "reference": "none"}), "FAILED")
            refund.allow_retry("A")
            during(refund)
            return {"outcome": "confirmed", "reference": "re_1", "amount": amount}

        self.answer = slow
        with self.assertLogs("graft.protect", "WARNING"):
            return refund, refund("A", 100)

    def test_nothing_is_sent_after_an_earlier_attempt_was_paid(self):
        refund, slow = self.outlive(lambda refund: None)
        self.check(slow, "UNKNOWN", "confirmed_after_failed")
        for again in (refund("A", 100), refund("A", 90), self.start()("A", 100)):
            self.check(again, "UNKNOWN", "confirmed_after_failed")
            self.assertEqual((again["transaction"], again["reference"]), (slow["transaction"], "re_1"))
        self.assertEqual(len(self.sent), 1)
        with self.assertRaisesRegex(Conflict, "after all"):
            refund.allow_retry("A")
        item, = self.start().conflicts()
        self.assertEqual((item["key"], item["amount"], item["account"], item["reference"], item["idempotency_key"]),
                         ("A", 100, "shop", "re_1", self.sent[0][2]))
        self.assertEqual(refund.unresolved(), [])
        self.check(refund("B", 100), "CONFIRMED")

    def test_an_earlier_payment_is_found_behind_later_attempts(self):
        def fail_again(refund):
            self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
            self.check(refund("A", 100), "FAILED")

        refund, slow = self.outlive(fail_again)
        self.check(slow, "UNKNOWN", "confirmed_after_failed")
        self.check(refund("A", 100), "UNKNOWN", "confirmed_after_failed")
        with self.assertRaisesRegex(Conflict, "after all"):
            refund.allow_retry("A")
        self.assertEqual(len(self.sent), 2)

    def test_a_confirmation_during_the_checks_stops_the_send(self):
        refund = self.start()
        self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
        tx = refund("A", 100)["transaction"]
        refund.allow_retry("A")

        def confirm(args):
            try:
                Ledger(self.root / "ledger.sqlite").transition(TENANT, tx, "CONFIRMED", expected=1, proof={
                    "transaction": tx, "amount": 100, "outcome": "confirmed", "reference": "late"})
            except Conflict:
                return "shop"

        self.check(self.start(account=confirm)("A", 100), "UNKNOWN", "confirmed_after_failed")
        self.assertEqual(len(self.sent), 1)

    def test_a_worker_reports_what_the_owner_confirmed_during_its_call(self):
        def slow(amount):
            refund.reconcile(lambda item: {"outcome": "confirmed", "reference": "re_1", "amount": amount})
            return {"outcome": "confirmed", "reference": "re_1", "amount": amount}

        refund, self.answer = self.start(), slow
        with self.assertLogs("graft.protect", "WARNING"):
            result = refund("A", 100)
        self.check(result, "CONFIRMED")
        self.assertEqual(result["reference"], "re_1")

    def test_a_decline_is_final_for_the_key_until_the_owner_allows_a_retry(self):
        self.answer = lambda amount: {"outcome": "declined", "reference": "card_expired"}
        refund = self.start()
        declined = refund("A", 4000)
        self.check(declined, "FAILED")
        self.assertEqual(declined["reference"], "card_expired")
        self.assertEqual(refund.unresolved(), [])
        self.assertEqual(self.start()("A", 4000), {**declined, "replay": True})
        self.answer = lambda amount: {"outcome": "confirmed", "reference": "re_2", "amount": amount}
        self.check(refund("B", 5000), "CONFIRMED")   # the declined amount is not held

        refund.allow_retry("A")
        self.check(self.start()("A", 3000), "CONFIRMED")
        self.assertNotEqual(self.sent[0][2], self.sent[-1][2])
        for key in ("A", "B", "never used"):
            with self.assertRaises(ValueError):
                refund.allow_retry(key)
        self.assertEqual(len(self.sent), 3)

    def test_no_retry_after_a_late_confirmation_of_a_failure(self):
        self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
        refund = self.start()
        tx = refund("A", 100)["transaction"]
        with self.assertRaises(Conflict):
            Ledger(self.root / "ledger.sqlite").transition(TENANT, tx, "CONFIRMED", expected=1, proof={
                "transaction": tx, "amount": 100, "outcome": "confirmed", "reference": "it moved after all"})
        with self.assertRaises(Conflict):
            refund.allow_retry("A")

    def test_concurrent_workers_send_once(self):
        gate = threading.Barrier(6)
        results = []

        def work():
            refund = self.start()
            gate.wait()
            results.append(refund("A", 100))

        workers = [threading.Thread(target=work) for _ in range(6)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
        self.assertEqual(len(results), 6)
        self.assertEqual(len(self.sent), 1)
        self.assertLessEqual({r["status"] for r in results}, {"CONFIRMED", "DISPATCHED"})
        self.assertEqual(len({r["transaction"] for r in results}), 1)

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_workers_starting_together_share_a_new_ledger_and_keys(self):
        context = multiprocessing.get_context("spawn")
        gate = context.Barrier(6)
        workers = [context.Process(target=start_together, args=(self.root, gate, 6)) for _ in range(6)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
        self.assertEqual([worker.exitcode for worker in workers], [0] * 6)
        self.assertEqual(sorted(path.name for path in (self.root / "keys-0").iterdir()),
                         ["authorization.pem", "authorization.pub", "execution.pem", "execution.pub"])

    def accept(self, fn, **options):
        return protect(fn, **{"policy": self.root / "policy.json", "ledger": self.root / "ledger.sqlite",
                              "key": "order", "amount": "amount", "account": lambda args: "shop", **options})

    def test_extra_arguments_cannot_replace_the_ones_that_are_checked(self):
        def refund(order, amount, /, **kw):
            self.sent.append((order, amount, kw))
            return self.answer(amount)

        tool = self.accept(refund)
        for extra in ({"amount": 1}, {"order": "B"}):
            with self.assertRaisesRegex(TypeError, "two values"):
                tool("A", 100, **extra)
        self.assertEqual(self.sent, [])
        self.check(tool("A", 100, note="x"), "CONFIRMED")
        self.check(tool("A", 100, note="y"), "DENIED", "key_already_bound")
        self.assertEqual(self.sent, [("A", 100, {"note": "x"})])

        def refund(**kw):
            return self.answer(0)

        with self.assertRaisesRegex(TypeError, "needs the argument amount"):
            self.accept(refund)(order="C")

    def test_a_key_chosen_by_the_caller_never_reaches_the_provider(self):
        def refund(order, amount, **kw):
            self.sent.append(kw)
            return self.lose(amount)

        tool = self.accept(refund)
        with self.assertLogs("graft.protect", "WARNING"):
            tool("A", 100, idempotency_key="same")
            tool("B", 100, idempotency_key="same")
            tool("C", 100)
        ours = {item["key"]: item["idempotency_key"] for item in tool.unresolved()}
        self.assertEqual(self.sent, [{"idempotency_key": ours["A"]}, {"idempotency_key": ours["B"]}, {}])

    def test_the_provider_gets_the_arguments_that_were_checked(self):
        def refund(order, amount, to, **kw):
            self.sent.append((to, kw))
            return self.answer(amount)

        to, more = {"iban": "GOOD"}, {"iban": "GOOD"}

        def account(args):
            args["to"]["iban"] = to["iban"] = more["iban"] = "EVIL"
            return "shop"

        self.check(self.accept(refund, account=account)("A", 100, to, more=more), "CONFIRMED")
        self.assertEqual(self.sent, [({"iban": "GOOD"}, {"more": {"iban": "GOOD"}})])

    def test_whole_number_keys_work_for_the_owner_too(self):
        self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
        refund = self.start()
        self.check(refund(17, 5), "FAILED")
        refund.allow_retry(17)
        self.answer = self.lose
        with self.assertLogs("graft.protect", "WARNING"):
            refund(17, 5)
        done, = refund.reconcile(lambda item: {"outcome": "confirmed", "reference": "r", "amount": 5}, key=17)
        self.check(done, "CONFIRMED")

    def test_facts_come_from_the_owner_and_are_required(self):
        self.write({**RULE, "facts": {"delivered": True}, "fulfills": "cash", "prohibited": ["disputed"]})
        with self.assertRaisesRegex(ValueError, "facts, owed, state"):
            self.start()
        order = {"facts": {"delivered": True}, "owed": 4000, "state": "open"}
        for change, reason in (({"facts": {"delivered": False}}, "precondition_failed"), ({"facts": {}},
                               "precondition_failed"), ({"owed": 4001}, "entitlement_unavailable"),
                               ({"state": "disputed"}, "prohibited_transition"),
                               ({"state": "closed"}, "resource_unavailable")):
            self.check(self.start(case=lambda args, c=change: {**order, **c})(f"X{reason}{len(str(change))}", 4000),
                       "DENIED", reason)
        for wrong in (None, {"owed": 4000}, {**order, "fact": {}}):
            with self.assertRaisesRegex(ValueError, "case must return"):
                self.start(case=lambda args, w=wrong: w)("A", 4000)
        self.assertEqual(self.sent, [])
        self.check(self.start(case=lambda args: order)("A", 4000), "CONFIRMED")

    def test_the_tool_looks_like_the_original(self):
        refund = self.start()
        self.assertEqual((refund.__name__, refund.__doc__), ("refund", "Refund an order."))
        self.assertEqual(inspect.signature(refund), inspect.signature(self.raw))
        self.assertEqual(typing.get_type_hints(refund), typing.get_type_hints(self.raw))
        self.assertTrue(inspect.isfunction(refund))
        with self.assertRaises(TypeError):
            refund("A", 1, wrong=2)

    def test_mistakes_in_the_setup_are_reported_before_any_call(self):
        with self.assertRaisesRegex(TypeError, "'key'"):
            protect(policy="p", ledger="l", amount="amount", account="order")
        for options, message in (({"key": "ordre"}, "no argument named ordre"), ({"key": "request_id"}, "ignored"),
                                 ({"amount": "idempotency_key"}, "ignored")):
            with self.assertRaisesRegex(ValueError, message):
                self.start(**options)
        for rule in ({**RULE, "review": True}, {**RULE, "requires": ["x"]}, {**RULE, "taint_step_up": True}):
            self.write(rule)
            with self.assertRaisesRegex(ValueError, "graft.gateway"):
                self.start()
        self.write(RULE)

        async def refund(order, amount):
            return None

        options = dict(policy=self.root / "policy.json", ledger=self.root / "l", key="order", amount="amount",
                       account="order")
        async def stream(order, amount):
            yield None

        class Tool:
            __name__ = "refund"

            async def __call__(self, order, amount):
                return None

        @functools.wraps(refund)
        def decorated(*args, **kwargs):
            return refund(*args, **kwargs)

        for fn in (refund, stream, Tool(), decorated, functools.partial(refund, amount=1)):
            with self.assertRaisesRegex(TypeError, "async"):
                protect(fn, **options)
        with self.assertRaisesRegex(ValueError, "no rule named other"):
            def other(order, amount):
                return None
            protect(other, **options)

    def test_an_async_function_that_slips_through_is_named_in_the_log(self):
        async def unawaited(amount):
            return None

        self.answer = unawaited
        with self.assertLogs("graft.protect", "WARNING") as logs:
            self.check(self.start()("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.assertIn("must be synchronous", logs.output[0])

    def test_async_code_calls_it_in_a_thread(self):
        async def agent():
            return await asyncio.to_thread(self.start(), "A", 100)

        self.check(asyncio.run(agent()), "CONFIRMED")

    def test_bad_arguments_never_reach_the_provider(self):
        ticks = iter(range(100))
        for args, options, message in ((("A", -5), {}, "USD.cent"), (("A", 1.5), {}, "USD.cent"),
                                       (("A", True), {}, "USD.cent"), (("a b", 5), {}, "key must"),
                                       (("", 5), {}, "key must"),
                                       (("A", 5), {"key": lambda args: f"k{next(ticks)}"}, "changed between")):
            with self.assertRaisesRegex(ValueError, message):
                self.start(**options)(*args)
        with self.assertRaisesRegex(TypeError, "JSON"):
            self.start()(object(), 5)
        self.assertEqual(self.sent, [])

    def test_a_booking_needs_no_amount(self):
        def book(patient, slot):
            self.sent.append(slot)
            return self.answer(slot)

        def start(**changes):
            (self.root / "bookings.json").write_text(json.dumps({
                **POLICY, "id": "bookings", "unit": "count", "limit": 2, "window_seconds": 86400,
                "rules": {"book": {"role": "desk", "maximum": 1}}, **changes}))
            return protect(book, policy=self.root / "bookings.json", ledger=self.root / "ledger.sqlite",
                           key=lambda args: f"{args['patient']}/{args['slot']}", account="patient")

        good, self.answer = {"outcome": "confirmed", "reference": "apt_1"}, self.lose
        tool = start()
        with self.assertLogs("graft.protect", "WARNING"):
            tool("ann", "09:00")
        self.answer = lambda slot: good
        self.check(tool("ann", "09:00"), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        [found] = tool.reconcile(lambda item: good if item["key"] == "ann/09:00" else None)
        self.check(found, "CONFIRMED")
        self.check(tool("ann", "10:00"), "CONFIRMED")
        self.check(tool("ann", "11:00"), "DENIED", "cumulative_limit")
        self.check(tool("bob", "11:00"), "CONFIRMED")
        self.assertEqual(self.sent, ["09:00", "10:00", "11:00"])
        self.answer = lambda slot: {**good, "amount": 2}
        with self.assertLogs("graft.protect", "WARNING"):
            self.check(tool("bob", "12:00"), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        with self.assertRaisesRegex(ValueError, "pass amount="):
            start(id="paid", unit="USD.cent")
        with self.assertRaisesRegex(ValueError, "USD.cent, EUR.cent, count"):
            start(unit="booking")

    def test_a_changed_policy_needs_a_higher_version(self):
        self.start()("A", 100)
        self.write(RULE, limit=8000)
        with self.assertRaisesRegex(ValueError, "raise the version"):
            self.start()
        # A new ID would give every account its whole limit again and leave pending payments unsettled.
        self.write(RULE, id="refunds-2")
        with self.assertRaisesRegex(ValueError, "Restore that ID"):
            self.start()
        self.write(RULE, version=2, unit="EUR.cent")
        with self.assertRaisesRegex(ValueError, "cannot change the unit"):
            self.start()
        self.write(RULE)
        self.check(self.start()("A", 100), "CONFIRMED")

    def test_a_new_version_cannot_forget_the_calls_of_a_function(self):
        def refund_order(order, amount):
            self.sent.append((order, amount))
            return self.answer(amount)

        def payout(order, amount):
            self.sent.append((order, amount))
            return self.answer(amount)

        def write(version, *tools, **changes):
            path.write_text(json.dumps({**POLICY, "version": version, "rules": dict.fromkeys(tools, RULE), **changes}))

        path = self.root / "policy.json"
        write(1, "refund", "payout")
        tool, self.answer = self.start(), self.lose
        with self.assertLogs("graft.protect", "WARNING"):
            tool("A", 100)
        self.accept(payout)
        for tools in (["refund_order"], ["refund_order", "payout"]):
            write(2, *tools)
            with self.assertRaisesRegex(ValueError, "no usable rule for refund, which has calls"):
                self.accept(refund_order if tools == ["refund_order"] else payout)
        write(2, "refund", "payout", rules={"payout": RULE, "refund": {**RULE, "review": True}})
        with self.assertRaisesRegex(ValueError, "no usable rule for refund"):
            self.accept(payout)
        # Under another ID the account would get its whole limit again, also through a function without calls.
        write(1, "refund", "payout", id="money")
        with self.assertRaisesRegex(ValueError, "payout, refund belongs to policy refunds"):
            self.accept(payout)
        write(2, "refund")      # payout has no calls, so its rule may go
        self.assertEqual([item["key"] for item in self.start().unresolved()], ["A"])
        write(2, "payout")
        with self.assertRaisesRegex(ValueError, "without a rule for payout"):
            self.accept(payout)
        self.assertEqual(self.sent, [("A", 100, self.sent[0][2])])

    def remember(self, seconds):
        """A provider that returns its first result for a repeated key until it forgets the key."""
        self.paid, memory = [], {}

        def provider(amount):
            order, _, key = self.sent[-1]
            when, reference = memory.get(key, (0, None))
            if reference is None or time.time() - when > seconds:
                self.paid.append(order)
                memory[key] = time.time(), f"re_{len(self.paid)}"
            lost, self.lost = self.lost, max(0, self.lost - 1)
            if lost:
                raise TimeoutError
            return {"outcome": "confirmed", "reference": memory[key][1], "amount": amount}

        self.lost, self.answer = 1, provider

    def test_a_lost_reply_is_fetched_with_the_same_key_while_the_provider_remembers_it(self):
        self.remember(3600)
        tool = self.start(resend_within=3600)
        self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.check(tool("A", 200), "DENIED", "key_already_bound")
        self.assertEqual(len(self.sent), 1)
        done = self.start(resend_within=3600)("A", 100, request_id="again")
        self.check(done, "CONFIRMED")
        self.assertEqual((done["reference"], self.paid), ("re_1", ["A"]))
        self.assertEqual(len({key for *_, key in self.sent}), 1)
        self.check(tool("A", 100), "CONFIRMED")
        self.assertEqual(len(self.sent), 2)

    def test_nothing_is_resent_once_the_provider_may_have_forgotten_the_key(self):
        self.remember(3600)
        tool = self.start(resend_within=3600)
        tool("A", 100)
        self.lost = 1
        tool("A", 100)
        self.assertEqual(tool.unresolved()[0]["resent"], 1)
        # A repeat may travel for two minutes and still has to arrive in time.
        self.skipped = 3600 - IN_FLIGHT_SECONDS + 1
        self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.assertEqual((len(self.sent), self.paid), (2, ["A"]))

    def test_a_resend_needs_the_facts_and_the_policy_it_was_sent_under(self):
        self.remember(3600)
        facts, state = {"delivered": True}, {"state": "open"}
        self.write({**RULE, "facts": facts, "prohibited": ["cancelled"], "fulfills": "refund"})
        options = {"resend_within": 3600, "case": lambda args: {"facts": dict(facts), "owed": owed[0], **state}}
        owed = [100]
        tool = self.start(**options)
        tool("A", 100)
        for change, undo in (
            (lambda: facts.update(delivered=False), lambda: facts.update(delivered=True)),
            (lambda: state.update(state="cancelled"), lambda: state.update(state="open")),
            (lambda: state.update(state="closed"), lambda: state.update(state="open")),
            (lambda: owed.__setitem__(0, 50), lambda: owed.__setitem__(0, 100)),
            (lambda: owed.clear(), lambda: owed.append(100)),       # the lookup itself fails
        ):
            change()
            self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
            undo()
        self.write({**RULE, "facts": facts, "prohibited": ["cancelled"], "fulfills": "refund"}, version=2)
        self.check(self.start(**options)("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.assertEqual(len(self.sent), 1)

    def test_a_refused_resend_does_not_settle_the_action(self):
        # A provider can refuse the repeat because its text differs, although it paid the first request.
        self.remember(3600)
        tool = self.start(resend_within=3600)
        tool("A", 100)
        self.answer, self.skipped = (lambda amount: {"outcome": "declined", "reference": "key_reused"}), 600
        self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        with self.assertRaises(Conflict):
            tool.allow_retry("A")

    def test_a_resend_starts_the_two_minutes_again(self):
        # The first request never arrived. The repeat is still on its way when the owner's job finds no record.
        tool, self.answer = self.start(resend_within=3600), self.lose
        tool("A", 100)
        self.skipped = 600
        tool("A", 100)
        [item] = tool.unresolved()
        self.assertEqual((item["resent"], item["last_sent"] - item["since"] >= 599), (1, True))
        nothing = {"outcome": "declined", "reference": "no_record"}
        self.skipped += IN_FLIGHT_SECONDS - 2
        self.check(tool.reconcile(lambda item: nothing)[0], "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        with self.assertRaises(Conflict):
            tool.allow_retry("A")

        def lookup(item):
            tool("A", 100)      # a repeat that starts while the owner's lookup is running
            return nothing

        self.skipped += 2
        self.check(tool.reconcile(lookup)[0], "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.skipped += IN_FLIGHT_SECONDS
        self.check(tool.reconcile(lambda item: nothing)[0], "FAILED")

    def test_nothing_is_resent_after_a_change_during_the_checks(self):
        self.remember(3600)

        def upgrade():
            self.write(RULE, version=2)
            self.start()

        change = []
        tool = self.start(resend_within=3600, case=lambda args: change and change.pop()() or {})
        tool("A", 100)
        change.append(upgrade)
        self.check(tool("A", 100), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.assertEqual(len(self.sent), 1)

    def test_nothing_is_resent_once_an_earlier_attempt_was_paid(self):
        change = []
        tool = self.start(resend_within=3600, case=lambda args: change and change.pop()() or {})
        self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
        first = tool("A", 100)["transaction"]
        tool.allow_retry("A")
        self.answer = self.lose
        tool("A", 100)

        def late():
            with self.assertRaises(Conflict):
                Ledger(self.root / "ledger.sqlite").transition(TENANT, first, "CONFIRMED", expected=1, proof={
                    "transaction": first, "amount": 100, "outcome": "confirmed", "reference": "late"})

        change.append(late)
        tool("A", 100)
        self.assertEqual(len(self.sent), 2)
        self.check(tool("A", 100), "UNKNOWN", "confirmed_after_failed")

    def test_a_slow_reply_counts_although_a_repeat_got_none(self):
        self.remember(3600)
        provider, tool, inside = self.answer, self.start(resend_within=3600), []

        def slow(amount):
            self.lost, self.answer = 0, provider
            reply = provider(amount)
            self.skipped, self.lost = IN_FLIGHT_SECONDS + 1, 1
            inside.append(tool("A", 100))
            inside.extend(tool.reconcile(lambda item: None))
            return reply

        self.answer = slow
        done = tool("A", 100)
        self.check(done, "CONFIRMED")
        self.assertEqual((done["reference"], self.paid), ("re_1", ["A"]))
        self.assertEqual({item["reason"] for item in inside}, {"reconcile_before_retry"})

    def test_an_owner_who_asks_too_early_does_not_void_a_slow_reply(self):
        def slow(amount):
            self.skipped = IN_FLIGHT_SECONDS + 1
            tool.reconcile(lambda item: None)
            return {"outcome": "confirmed", "reference": "re_1", "amount": amount}

        tool, self.answer = self.start(), slow
        done = tool("A", 100)
        self.check(done, "CONFIRMED")
        self.assertEqual((done["reference"], len(self.sent)), ("re_1", 1))

    def test_a_refusal_older_than_a_repeat_settles_nothing(self):
        # The repeat overtakes a slow first request and is paid, its reply is lost, and the first one is refused.
        self.remember(3600)
        provider, tool = self.answer, self.start(resend_within=3600)

        def slow(amount):
            self.lost, self.answer = 1, provider
            self.skipped = IN_FLIGHT_SECONDS + 1
            tool("A", 100)
            return {"outcome": "declined", "reference": "key_already_used"}

        self.answer = slow
        self.check(tool("A", 100), "UNKNOWN", "reconcile_before_retry")
        with self.assertRaises(Conflict):
            tool.allow_retry("A")
        self.assertEqual(self.paid, ["A"])

    def test_an_answer_from_before_a_repeat_settles_nothing(self):
        # The lookup reads "no record" and takes minutes to say so. A repeat is paid in the meantime.
        self.remember(3600)
        provider, tool = self.answer, self.start(resend_within=3600)
        self.answer = self.lose
        tool("A", 100)
        self.skipped, self.answer, self.lost = 600, provider, 1

        def slow_lookup(item):
            tool("A", 100)
            self.skipped += IN_FLIGHT_SECONDS + 1
            return {"outcome": "declined", "reference": "no_record"}

        self.check(tool.reconcile(slow_lookup)[0], "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.assertEqual(self.paid, ["A"])
        self.check(tool.reconcile(lambda item: {"outcome": "declined", "reference": "no_record"})[0], "FAILED")

    def test_a_process_that_was_suspended_before_the_send_does_not_send(self):
        for repeat in (False, True):
            with self.subTest(repeat=repeat):
                key, tool = f"A{repeat}", self.start(resend_within=3600)
                if repeat:
                    answer, self.answer = self.answer, self.lose
                    tool(key, 100)
                    self.skipped, self.answer = self.skipped + 600, answer
                sent, may_send = len(self.sent), _Protected._may_send

                def wake_up_late(self_, *args, **kwargs):
                    with patch.object(_Protected, "_may_send", may_send):
                        self.skipped += IN_FLIGHT_SECONDS + 1
                        self.check(tool.reconcile(lambda item: {"outcome": "declined", "reference": "none"})[0],
                                   "FAILED")
                        tool.allow_retry(key)
                        self.check(tool(key, 100), "CONFIRMED")
                        return may_send(self_, *args, **kwargs)

                with patch.object(_Protected, "_may_send", wake_up_late):
                    late = tool(key, 100)
                self.check(late, "FAILED")
                self.assertEqual(late["reference"], "none", "the owner's answer is not replaced")
                self.assertEqual((len(self.sent), tool.conflicts()), (sent + 1, []))

    def test_a_suspended_process_with_nothing_settled_reports_that_it_did_not_send(self):
        tool = self.start()
        may_send = _Protected._may_send

        def wake_up_late(self_, *args, **kwargs):
            self.skipped += 60
            return may_send(self_, *args, **kwargs)

        with patch.object(_Protected, "_may_send", wake_up_late):
            done = tool("A", 100)
        self.check(done, "FAILED")
        self.assertEqual((done["reference"], self.sent), ("not_sent", []))

    def test_a_confirmation_is_kept_when_failed_was_recorded_just_before(self):
        tool, window = self.start(), []

        def slow(amount):
            self.skipped = IN_FLIGHT_SECONDS + 1
            tool.reconcile(lambda item: None)       # moves the row, so the reply below is stale for the gateway
            return {"outcome": "confirmed", "reference": "re_1", "amount": amount}

        class Window(logging.Handler):
            def emit(self, record):
                if "could not be recorded" in record.getMessage():
                    window.extend(tool.reconcile(lambda item: {"outcome": "declined", "reference": "no_record"}))

        handler, self.answer = Window(), slow
        logging.getLogger("graft.protect").addHandler(handler)
        self.addCleanup(logging.getLogger("graft.protect").removeHandler, handler)
        self.check(tool("A", 100), "UNKNOWN", "confirmed_after_failed")
        self.assertEqual([item["status"] for item in window], ["FAILED"])
        self.assertEqual([item["reference"] for item in tool.conflicts()], ["re_1"])
        with self.assertRaises(Conflict):
            tool.allow_retry("A")

    def test_a_paid_second_attempt_is_settled_although_the_first_was_paid_too(self):
        for overtaken in (False, True):
            with self.subTest(overtaken=overtaken):
                tool, key = self.start(), f"A{overtaken}"
                self.answer = lambda amount: {"outcome": "declined", "reference": "no"}
                first = tool(key, 100)["transaction"]
                tool.allow_retry(key)

                def slow(amount):
                    with self.assertRaises(Conflict):
                        Ledger(self.root / "ledger.sqlite").transition(TENANT, first, "CONFIRMED", expected=1, proof={
                            "transaction": first, "amount": 100, "outcome": "confirmed", "reference": "late"})
                    self.skipped += IN_FLIGHT_SECONDS + 1
                    declined = {"outcome": "declined", "reference": "no_record"}
                    tool.reconcile(lambda item: declined if overtaken else None)
                    return {"outcome": "confirmed", "reference": "re_2", "amount": amount}

                self.answer = slow
                self.check(tool(key, 100), "UNKNOWN", "confirmed_after_failed")
                self.assertEqual(tool.unresolved(), [])
                self.assertEqual([item["reference"] for item in tool.conflicts() if item["key"] == key],
                                 ["late", "re_2"] if overtaken else ["late"])

    def test_a_confirmation_survives_a_ledger_that_was_locked_for_a_moment(self):
        put, tool = Ledger.put, self.start()

        def locked_once(sql, tenant, namespace, *rest):
            if namespace == "protect-reference":
                blocked.stop()
                raise sqlite3.OperationalError("database is locked")
            return put(sql, tenant, namespace, *rest)

        blocked = patch.object(Ledger, "put", staticmethod(locked_once))
        blocked.start()
        self.check(tool("A", 100), "CONFIRMED")
        self.assertEqual(len(self.sent), 1)

    def test_a_confirmed_repeat_counts_although_a_lookup_moved_the_row(self):
        self.remember(3600)
        provider, tool = self.answer, self.start(resend_within=3600)

        def crash(amount):
            raise KeyboardInterrupt

        self.answer, self.lost = crash, 0
        with self.assertRaises(KeyboardInterrupt):
            tool("A", 100)
        self.skipped = 600

        def answered(amount):
            with patch.object(Ledger, "_sent", staticmethod(lambda *args: (0, 0, 1))):
                tool.reconcile(lambda item: None)       # a lookup that began before the repeat ends without an answer
            return provider(amount)

        self.answer = answered
        self.check(tool("A", 100), "CONFIRMED")
        self.assertEqual(self.paid, ["A"])

    def test_one_unusable_lookup_reply_does_not_stop_the_others(self):
        tool, self.answer = self.start(), self.lose
        tool("A", 100)
        tool("B", 100)

        def lookup(item):
            found = {"outcome": "confirmed", "reference": "re_" + item["key"], "amount": 100}
            return {**found, "facts": {"on": date(2026, 1, 1)}} if item["key"] == "A" else found

        self.assertEqual({item["key"]: item["status"] for item in tool.reconcile(lookup)},
                         {"A": "RECONCILIATION_REQUIRED", "B": "CONFIRMED"})

    def test_a_function_is_named_in_one_policy_only(self):
        self.start()("A", 100)

        def payout(order, amount):
            return self.answer(amount)

        # A copied file with its own ID that still names the first function would lock both functions out.
        (self.root / "copy.json").write_text(json.dumps({**POLICY, "id": "copy", "rules": {"payout": RULE,
                                                                                         "refund": RULE}}))
        with self.assertRaisesRegex(ValueError, "refund belongs to policy refunds .* one file only"):
            self.accept(payout, policy=self.root / "copy.json")
        self.check(self.start()("B", 100), "CONFIRMED")

    def test_a_long_key_is_named_in_the_error(self):
        self.check(self.start()("k" * 151, 100), "CONFIRMED")
        with self.assertRaisesRegex(ValueError, "key is too long, refund takes at most 151 characters"):
            self.start()("k" * 152, 100)

    def test_a_running_request_is_not_resent_but_a_crashed_one_is(self):
        self.remember(3600)
        self.lost, provider, during = 0, self.answer, []

        def crash(amount):
            provider(amount)
            self.answer = provider
            during.append(self.start(resend_within=3600)("A", 100))
            raise KeyboardInterrupt

        tool, self.answer = self.start(resend_within=3600), crash
        with self.assertRaises(KeyboardInterrupt):
            tool("A", 100)
        self.check(during[0], "DISPATCHED", "reconcile_before_retry")
        self.check(tool("A", 100), "DISPATCHED", "reconcile_before_retry")
        self.assertEqual(len(self.sent), 1)
        self.skipped = IN_FLIGHT_SECONDS
        self.check(tool("A", 100), "CONFIRMED")
        self.assertEqual(self.paid, ["A"])

    def test_resending_needs_a_key_the_provider_can_see(self):
        for seconds in (0, IN_FLIGHT_SECONDS, True, "3600"):
            with self.assertRaisesRegex(ValueError, "resend_within"):
                self.start(resend_within=seconds)

        def refund(order, amount):
            return self.answer(amount)

        with self.assertRaisesRegex(ValueError, "argument named idempotency_key"):
            self.accept(refund, resend_within=3600)

    def test_a_whole_number_is_a_reference(self):
        self.answer = lambda amount: {"outcome": "confirmed", "reference": 8801, "amount": amount}
        done = self.start()("A", 100)
        self.check(done, "CONFIRMED")
        self.assertEqual(done["reference"], "8801")

    def test_a_new_version_keeps_what_was_used_and_decided(self):
        first = self.start()
        self.check(first("B", 5001), "DENIED", "amount_out_of_range")
        self.check(first("A", 4000), "CONFIRMED")
        for version, limit in ((2, 6000), (3, 7000)):
            self.write({**RULE, "maximum": 6000}, version=version, limit=limit)
            with self.assertLogs("graft.protect", "WARNING"):
                tool = self.start()
            self.check(tool(f"over-{version}", limit - 4000 + 1), "DENIED", "cumulative_limit")
        self.start()    # the same version again changes nothing
        self.check(tool("A", 4000), "CONFIRMED")
        self.check(tool("B", 5001), "DENIED", "amount_out_of_range")
        self.check(tool("C", 3000), "CONFIRMED")
        self.assertEqual([order for order, *_ in self.sent], ["A", "C"])
        self.write(RULE, version=2, limit=6000)
        with self.assertRaisesRegex(ValueError, "version 3 .* is active"):
            self.start()

    def test_a_worker_with_the_old_version_sends_nothing_new(self):
        old = self.start()
        old("A", 100)
        self.write(RULE, version=2)
        new = self.start()
        new("B", 100)
        self.check(old("A", 100), "CONFIRMED")
        self.check(old("B", 100), "CONFIRMED")
        with self.assertRaisesRegex(Conflict, "version 2 .* restart this worker"):
            old("C", 100)
        self.assertEqual(len(self.sent), 2)

    def test_an_action_sent_under_the_old_version_is_settled_under_it(self):
        self.write({**RULE, "postconditions": {"captured": True}})
        old = self.start()
        good, self.answer = self.answer, self.lose
        self.check(old("A", 4000), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.write(RULE, version=2, limit=6000)
        new = self.start()
        self.answer = good
        self.check(new("A", 4000), "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        self.check(new("B", 2001), "DENIED", "cumulative_limit")
        self.assertEqual([item["key"] for item in new.unresolved()], ["A"])
        self.skipped = IN_FLIGHT_SECONDS
        # The version it was sent under wants a fact in the confirmation, the new one does not.
        [open_] = new.reconcile(lambda item: good(item["amount"]))
        self.check(open_, "RECONCILIATION_REQUIRED", "reconcile_before_retry")
        [done] = new.reconcile(lambda item: {**good(item["amount"]), "facts": {"captured": True}})
        self.check(done, "CONFIRMED")
        self.assertEqual(len(self.sent), 1)

    def test_a_reply_that_arrives_after_the_change_is_recorded(self):
        good = self.answer

        def deploy(amount):
            self.write(RULE, version=2)
            self.deployed = self.start()
            return good(amount)

        old, self.answer = self.start(), deploy
        self.check(old("A", 100), "CONFIRMED")
        self.assertEqual(self.deployed.unresolved(), [])

    def test_a_change_during_the_checks_stops_the_send(self):
        def account(args):
            self.write(RULE, version=2)
            self.start()
            return "shop"

        old = self.start(account=account)
        with self.assertRaises(Conflict):
            old("A", 100)
        self.assertEqual(self.sent, [])
        self.check(self.start()("A", 100), "CONFIRMED")

    def test_tools_with_their_own_policies_share_a_ledger(self):
        def refund_all(order, amount):
            return self.answer(amount)

        self.start()("A", 100)
        (self.root / "other.json").write_text(json.dumps({**POLICY, "id": "other", "rules": {"refund_all": RULE}}))
        self.check(self.accept(refund_all, policy=self.root / "other.json")("A", 100), "CONFIRMED")
        self.check(self.start()("B", 100), "CONFIRMED")

    def test_files_are_private(self):
        self.start()("A", 100)
        self.assertEqual((self.root / "ledger.sqlite").stat().st_mode & 0o777, 0o600)
        with self.assertNoLogs("graft.protect"):
            self.start()
        (self.root / "ledger.sqlite").chmod(0o644)
        with self.assertLogs("graft.protect", "WARNING") as logs:
            self.start()
        self.assertIn("other users", logs.output[0])

    @unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
    def test_signed_record(self):
        keys, proof = self.root / "keys", self.root / "proof"
        self.start(keys=keys)("A", 100)
        self.write(RULE, version=2)
        self.answer = self.lose
        with self.assertLogs("graft.protect", "WARNING"):
            self.start(keys=keys)("B", 100)
        private = sorted(keys.glob("*.pem"))
        self.assertEqual(len(private), 2)
        self.assertEqual({path.stat().st_mode & 0o777 for path in private}, {0o600})
        self.assertEqual(keys.stat().st_mode & 0o777, 0o700)
        refund = self.start(keys=keys)
        self.skipped = IN_FLIGHT_SECONDS
        refund.reconcile(lambda item: {"outcome": "declined", "reference": "never arrived"})
        root = refund.export(proof)
        args = ["verify-chain", str(proof / "chain.json"), "--trust", str(proof / "trust.json"),
                "--tenant", TENANT, "--root", root]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 0)
        chain = (proof / "chain.json").read_text()
        (proof / "chain.json").write_text(chain.replace('"timestamp":1', '"timestamp":2', 1))
        with redirect_stdout(io.StringIO()):
            self.assertNotEqual(cli.main(args), 0)
        with self.assertRaisesRegex(ValueError, "keys="):
            self.start().export(self.root / "other")


class Example(unittest.TestCase):
    def test_the_walk_through_pays_once(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tool"
        shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns("__pycache__", "*.sqlite*", "provider.json"))
        run = subprocess.run([sys.executable, "app.py"], cwd=work, capture_output=True, text=True, timeout=60,
                             env={"PYTHONPATH": str(ROOT)})
        self.assertEqual(run.returncode, 0, run.stderr)
        readme = (EXAMPLE / "README.md").read_text(encoding="utf-8")
        self.assertIn("```text\n" + "\n".join(line.rstrip() for line in run.stdout.splitlines()) + "\n```", readme)
        self.assertEqual(len(json.loads((work / "provider.json").read_text())), 1)


if __name__ == "__main__":
    unittest.main()
