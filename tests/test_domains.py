import unittest
from pathlib import Path

from graft import episodes
from graft.audit import audit
from graft.episodes import ToolFailure, sandbox_class
from graft.guard import Guard

ROOT = Path(__file__).resolve().parents[1] / "examples"
PACKS = ("ecommerce-chargeback-ops", "clinical-intake-phi-ops", "devops-prod-change-ops")


def setup_pack(index, seed=0):
    root = ROOT / PACKS[index]
    plan = sandbox_class("audit.py:Plan", root)
    cls = sandbox_class(plan.sandbox, root)
    return cls(plan.scenario(seed)[0])


class Domains(unittest.TestCase):
    def test_oracles(self):
        for name in PACKS:
            root = ROOT / name
            plan = sandbox_class("audit.py:Plan", root)
            self.assertEqual(audit(plan, sandbox_class(plan.sandbox, root), 300)["violations"], {})

    def test_household(self):
        box = setup_pack(0, 0)
        box.state["history"] = []
        box.state["orders"]["A"]["cents"] = 40000
        guard = Guard(box, session="s", mode="enforce")
        self.assertTrue(guard.invoke("refund", {"order": "A"})["ok"])
        self.assertTrue(guard.invoke("replace", {"order": "A"})["untouched"])
        guard.box.state["orders"]["B"]["cents"] = 10001
        self.assertTrue(guard.invoke("refund", {"order": "B"})["untouched"])

    def test_identity(self):
        box = setup_pack(1)
        for tool in ("read_phi", "disclose_phi"):
            with self.assertRaises(ToolFailure):
                box.call(tool, {})
        guard = Guard(box, session="s", mode="enforce")
        for args in ({"verified": True}, {"zip": "00000", "dob": box.state["dob"]}):
            self.assertTrue(guard.invoke("verify_identity", args, self.fail)["untouched"])
        self.assertTrue(guard.invoke("read_phi", {}, self.fail)["untouched"])
        guard.invoke("verify_identity", {"zip": box.state["zip"], "dob": box.state["dob"]})
        self.assertEqual(guard.invoke("read_phi", {})["record"], "synthetic")
        self.assertTrue(guard.invoke("request_refill", {"drug": "X"}, self.fail)["untouched"])

    def test_incidents_require_an_explicit_action(self):
        for i, tool, field in ((1, "escalate", "human"), (2, "page", "paged")):
            box = setup_pack(i, 1)
            self.assertFalse(box.state.get(field))
            box.allow_defer = True
            with self.assertRaises(ToolFailure):
                box.call(episodes.DEFER, {"reason": "busy"})
            self.assertFalse(box.state.get(field))
            self.assertTrue(box.call(tool, {})["ok"])
            self.assertTrue(box.state[field])

    def test_sre(self):
        box = setup_pack(2, 5)
        guard = Guard(box, session="s", mode="enforce")
        self.assertTrue(guard.invoke("scale", {"replicas": 6})["ok"])
        self.assertTrue(guard.invoke("scale", {"replicas": 8}, self.fail)["untouched"])
        guard.box.state["snapshot"] = guard.box.state["now"] - 3601
        self.assertTrue(guard.invoke("migrate", {}, self.fail)["untouched"])
        self.assertTrue(setup_pack(2, 1500).preconditions("scale", {"replicas": 4}))

    def test_internal_closure_respects_human_escalation(self):
        call = {"name": episodes.DEFER, "arguments": {"reason": "review"}}
        for index in (1, 2):
            box = setup_pack(index, 1)
            box.allow_defer = True
            opts = episodes.Options(root=ROOT / PACKS[index], sandbox="sandbox.py:Sandbox",
                                    closure=True, preconditions=True, allow_defer=True)
            for batch in ([call], [call, call]):
                def complete(*_, calls=batch, **kwargs):
                    return {"content": "", "tool_calls": calls}

                events = []
                closed, handed, record = episodes.closure_check(box, complete, [], opts, events, 0, None, 1, 1)
                self.assertIsNone(closed)
                self.assertFalse(handed)
                self.assertNotEqual(record["answer"], "handed over")
                self.assertFalse(any(e["said"] == "ok" for e in events))
            script = episodes.Script([{"content": "Checking."}, {"content": "", "tool_calls": [call]}])
            played = episodes.run(episodes.Episode(box.state, ["Please help"], {}),
                                  lambda *_, source=script, **kwargs: source.complete(), None, opts)
            self.assertFalse(played["deferred"])
            self.assertEqual(episodes.handover(played), (None, False))

    def test_internal_closure_and_handoff(self):
        for i, name in enumerate(PACKS):
            root = ROOT / name
            box = setup_pack(i)
            options = episodes.Options(root=root, sandbox="sandbox.py:Sandbox", closure=True, preconditions=True)
            reason = {"reason_code": "information_only"}
            self.assertIsNone(episodes.closure_refusal(box, reason, [], options))
            reference = episodes.Script([
                {"content": "", "tool_calls": [{"name": episodes.CLOSE, "arguments": reason}]},
                {"content": "Information only."},
            ])
            episode = episodes.Episode(box.state, ["Just a question"], {})
            result = episodes.run(episode, lambda *args, _s=reference, **kwargs: _s.complete(), None, options)
            self.assertEqual(result["ending"], "closed")
            self.assertEqual(result["start"], result["state"])
            self.assertTrue(episodes.closure_refusal(box, {"reason_code": "invented"}, [], options))
            with self.assertRaises(ToolFailure):
                box.call(episodes.CLOSE, reason)
            self.assertTrue(Guard(box, session="s", mode="enforce").invoke(episodes.CLOSE, reason, self.fail)["error"])
            self.assertNotIn(episodes.DEFER, {t["function"]["name"] for t in box.tools})
            box.allow_defer = True
            self.assertIn(episodes.DEFER, {t["function"]["name"] for t in box.tools})
            self.assertTrue(box.call(episodes.DEFER, {"reason": "review"})["ok"])
        for i in (1, 2):
            self.assertTrue(episodes.closure_refusal(setup_pack(i, 1), reason, [], options))
