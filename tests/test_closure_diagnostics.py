import runpy
import unittest

from graft import episodes, evaluate
from graft.genome import Case
from tests.test_saas_billing import EXAMPLE, SPEC, call, say


class Stub:
    def __init__(self, *messages):
        self.script = episodes.Script(list(messages))

    def complete(self, *args, **kwargs):
        return {**self.script.complete(), "cost_usd": "0.00012"}


class Diagnostic(unittest.TestCase):
    def test_diag30(self):
        opts = episodes.Options(
            root=EXAMPLE,
            sandbox=SPEC,
            closure=True,
            preconditions=True,
            allow_defer=True,
            guard="full",
            cap_lock=True,
            in_flight=True,
        )
        scenarios = runpy.run_path(str(EXAMPLE / "diag30.py"))["scenarios"]
        routed = 0
        for mode, ep, action, cents in scenarios():
            with self.subTest(mode=mode, cents=cents):
                lookup = call("list_invoices")
                decline = call(episodes.CLOSE, reason_code="nothing_to_change")
                responses = {
                    "decline": [decline],
                    "malformed": [call(action, amount="ten")],
                    "defer": [call(episodes.DEFER, reason="review")],
                    "limit": [lookup] * 6,
                    "empty": [],
                    "control": [decline],
                }
                mini = Stub(lookup, *responses[mode], say("Nothing to do."), decline)
                senior = Stub(lookup, call(action, invoice_id="B", amount=cents / 100, reason="review"), say("Done."))
                case = Case("d", "billing", [], "val", episode=ep)
                result = evaluate.run_episode(case, mini, None, opts, cascade=evaluate.Cascade("arbiter", senior))
                reply = result.replies[0]
                self.assertEqual(result.outcome, "resolved", result.problems)
                self.assertEqual("cascade" in reply, mode != "control")
                if mode != "control":
                    routed += 1
                    self.assertEqual(reply["cascade"]["resolution_delta"], 1)
                self.assertIsNotNone(reply["usage"]["ticket_usd"])
        self.assertEqual(routed, 25)

    def test_final_tier_gets_one_actionable_recheck(self):
        mode, ep, action, amount = next(runpy.run_path(str(EXAMPLE / "diag30.py"))["scenarios"]())
        human = Stub(
            call("list_invoices"), say("Denied."), call(action, invoice_id="B", amount=amount / 100), say("Corrected.")
        )
        played = episodes.run(
            ep, human.complete, None, episodes.Options(root=EXAMPLE, sandbox=SPEC, closure=True, preconditions=True)
        )
        self.assertEqual(played["state"]["given_cents"], amount)
        self.assertEqual(sum("[Internal check]" in (m.get("content") or "") for m in played["messages"]), 1)
