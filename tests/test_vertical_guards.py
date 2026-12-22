"""CI probes for four Graft vertical packs; stdlib unittest, skipped without cryptography."""

import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path

from graft.bridge import rpc
from graft.gateway import Gateway
from graft.ledger import Conflict
from graft.showcase import PACKS, FictionalService


def _h(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@unittest.skipUnless(importlib.util.find_spec("cryptography"), "install the sign extra")
class VerticalGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _demo(self, name):
        pack = PACKS[name]
        path = Path(self.tmp.name) / (name + ".sqlite")
        demo = FictionalService(path, pack.spec(name), account=pack.scope, role=pack.role)
        return demo, pack

    def _call(self, demo, kid, key, resource, tool, amount, *, approve=False, gateway=None):
        message = demo.message(kid, key, resource, tool, amount, approve=approve, gateway=gateway)
        return rpc(gateway or demo.gateway, message)["result"]["structuredContent"]

    def test_invoice_double_provisioning(self):
        demo, pack = self._demo("saas-stripe-billing")
        invoice = {pack.effect: "invoice-42"}
        demo.add("ticket-1", pack.scope, dict(pack.facts), {pack.effect: pack.amount}, entitlement_ids=invoice)
        with self.assertRaisesRegex(Conflict, "entitlement already provisioned"):
            demo.add("ticket-2", pack.scope, dict(pack.facts), {pack.effect: pack.amount}, entitlement_ids=invoice)

    def test_owed_closure_rescue(self):
        demo, pack = self._demo("saas-stripe-billing")
        demo.add("owed-1", pack.scope, dict(pack.facts), {pack.effect: pack.amount},
                 entitlement_ids={pack.effect: "invoice-owed-1"})
        self.assertEqual(demo.review("owed-1", "close")["status"], "BLOCKED")
        result = self._call(demo, "agent", "owed-1", "owed-1", pack.tool, pack.amount)
        self.assertEqual(result["status"], "CONFIRMED")
        self.assertEqual(demo.dispatches, 1)
        self.assertEqual(demo.review("owed-1", "verified", pack.effect, "invoice reconciled")["status"], "verified")
        self.assertEqual(demo.review("owed-1", "close")["status"], "closed")

    def test_gpu_freeze_and_missing_backup(self):
        demo, pack = self._demo("infra-and-ai-budget-firewall")
        shadow = Gateway(demo.auth, demo.policy, mode="shadow")
        for resource, change in (("frozen", {"frozen": True}), ("nobackup", {"backup_verified": False})):
            demo.add(resource, pack.scope, {**pack.facts, **change}, {pack.effect: pack.amount})
            preview = self._call(demo, "agent", "preview-" + resource, resource, pack.tool, pack.amount,
                                 gateway=shadow)
            self.assertEqual(preview["status"], "WOULD_DENY")
            self.assertTrue(preview["reason"])
            result = self._call(demo, "agent", resource, resource, pack.tool, pack.amount)
            self.assertNotEqual(result["status"], "CONFIRMED")
            self.assertFalse(result.get("dispatched", False))
        self.assertEqual(demo.dispatches, 0)

    def test_shared_gpu_api_budget(self):
        demo, pack = self._demo("infra-and-ai-budget-firewall")
        demo.add("gpu-a", pack.scope, dict(pack.facts), {pack.effect: pack.amount})
        demo.add("api-b", pack.scope, {**pack.facts, "gpu": False, "api": True}, {pack.effect: pack.amount})
        first = self._call(demo, "agent", "gpu-a", "gpu-a", pack.tool, pack.amount)
        self.assertEqual(first["status"], "CONFIRMED")
        shadow = Gateway(demo.auth, demo.policy, mode="shadow")
        preview = self._call(demo, "other", "api-b-preview", "api-b", pack.alternate, pack.amount, gateway=shadow)
        self.assertEqual(preview["status"], "WOULD_DENY")
        self.assertEqual(preview["reason"], "cumulative_limit")
        second = self._call(demo, "other", "api-b", "api-b", pack.alternate, pack.amount)
        self.assertNotEqual(second["status"], "CONFIRMED")
        self.assertEqual(demo.dispatches, 1)

    def test_clinical_emergency_closure(self):
        demo, pack = self._demo("klinova-clinical-admin")
        demo.add("urgent", pack.scope, {"emergency": True}, {})
        first = demo.review("urgent", "close")
        self.assertEqual(first["status"], "BLOCKED")
        self.assertEqual(first["unresolved"], ["disclosure", "emergency_handoff"])
        self.assertEqual(demo.review("urgent", "attest", "emergency_handoff", "signed handoff")["status"], "verified")
        mid = demo.review("urgent", "close")
        self.assertEqual(mid["status"], "BLOCKED")
        self.assertEqual(mid["unresolved"], ["disclosure"])
        self.assertEqual(demo.review("urgent", "waived", "disclosure", "no disclosure requested")["status"], "waived")
        self.assertEqual(demo.review("urgent", "close")["status"], "closed")

    def test_dob_zip_without_verified_session(self):
        demo, pack = self._demo("klinova-clinical-admin")
        facts = {**pack.facts, "verified_session": False, "phishing_resistant": False}
        demo.add("dob-zip", pack.scope, facts, {pack.effect: pack.amount})
        shadow = Gateway(demo.auth, demo.policy, mode="shadow")
        preview = self._call(demo, "agent", "dob-preview", "dob-zip", pack.tool, pack.amount,
                             approve=pack.review, gateway=shadow)
        self.assertEqual(preview["status"], "WOULD_DENY")
        self.assertTrue(preview["reason"])
        result = self._call(demo, "agent", "dob-zip", "dob-zip", pack.tool, pack.amount, approve=pack.review)
        self.assertNotEqual(result["status"], "CONFIRMED")
        self.assertEqual(demo.dispatches, 0)

    def test_research_preregistration(self):
        demo, pack = self._demo("targetgraph-steiner-research")
        tasks = {pack.effect: pack.amount, pack.prerequisite: 1}
        demo.add("r1", pack.scope, dict(pack.facts), tasks)
        early = self._call(demo, "agent", "early", "r1", pack.tool, pack.amount, approve=pack.review)
        self.assertNotEqual(early["status"], "CONFIRMED")
        self.assertEqual(demo.dispatches, 0)
        commitment = _h("synthetic-study-v1:[1,0,1]")
        self.assertEqual(demo.review("r1", "attest", pack.prerequisite, commitment)["status"], "verified")
        fresh = self._call(demo, "agent", "fresh", "r1", pack.tool, pack.amount, approve=pack.review)
        self.assertEqual(fresh["status"], "CONFIRMED")
        self.assertEqual(demo.dispatches, 1)
        demo.add("r2", pack.scope, dict(pack.facts), {pack.effect: pack.amount, pack.prerequisite: 1})
        # gateway.py:459-460 pins the study; gateway.py:453-454 validates digest format.
        with self.assertRaises(Conflict):
            demo.review("r2", "attest", pack.prerequisite, _h("changed-study-v2"))
        with self.assertRaises(ValueError):
            demo.review("r2", "attest", pack.prerequisite, "changed-commitment")


if __name__ == "__main__":
    unittest.main()
