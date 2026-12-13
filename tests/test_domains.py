import unittest
from pathlib import Path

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
        self.assertTrue(setup_pack(1, 1).state["human"])
        self.assertTrue(setup_pack(2, 1).state["paged"])

    def test_sre(self):
        box = setup_pack(2, 5)
        guard = Guard(box, session="s", mode="enforce")
        self.assertTrue(guard.invoke("scale", {"replicas": 6})["ok"])
        self.assertTrue(guard.invoke("scale", {"replicas": 8}, self.fail)["untouched"])
        guard.box.state["snapshot"] = guard.box.state["now"] - 3601
        self.assertTrue(guard.invoke("migrate", {}, self.fail)["untouched"])
        self.assertTrue(setup_pack(2, 1500).preconditions("scale", {"replicas": 4}))
