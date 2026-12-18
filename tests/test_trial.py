import sqlite3
import tempfile
import unittest
from pathlib import Path

from graft.trial import Ledger, bounds, paired_economics, summary


class Trial(unittest.TestCase):
    def test_exact(self):
        self.assertAlmostEqual(bounds(0, 192)["single"], 1 - 0.05 ** (1 / 192))
        self.assertGreater(bounds(0, 180)["bonferroni"], 0.02)
        self.assertLess(bounds(0, 192)["bonferroni"], 0.02)
        self.assertGreater(bounds(1, 192)["single"], 0.02)
        self.assertEqual(bounds(192, 192)["single"], 1)
        rows = [
            dict(
                single=dict(outcome="blocked", closed=True, usd="0.001"), cascade=dict(outcome="resolved", usd="0.002")
            )
        ]
        self.assertEqual(summary(rows)["single"]["false_closure"], 1)

    def test_atomic_limits_under_low_precision(self):
        from decimal import localcontext

        with tempfile.TemporaryDirectory() as d, localcontext() as context:
            context.prec = 2
            meter = Ledger(Path(d) / "ledger")
            with self.assertRaises(RuntimeError):
                meter.invoke("a", "blind", "0.001", self.fail)
            meter.start("campaign")
            with self.assertRaises(ValueError):
                meter.record("campaign", -1, "bogus", {})
            with self.assertRaises(RuntimeError):
                meter.record("other", 0, "single", {})
            with self.assertRaises(RuntimeError):
                meter.invoke("a", "blind", "1.84", self.fail)
            with self.assertRaises(RuntimeError):
                meter.invoke("b", "blind", "0.0000000001", lambda: {"cost_usd": "0.0000000009"})
            with self.assertRaises(RuntimeError):
                meter.invoke("c", "blind", "0.001", self.fail)

    def test_budget(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ledger"
            meter = Ledger(path)
            meter.start("campaign")
            with self.assertRaises(sqlite3.IntegrityError):
                Ledger(path).start("campaign")
            with self.assertRaises(sqlite3.IntegrityError):
                Ledger(path).start("reshuffled")
            meter.invoke("a", "blind", "1.80", lambda: {"cost_usd": "1.799999999"})
            with self.assertRaises(RuntimeError):
                meter.invoke("b", "blind", "0.000000002", self.fail)
            meter.invoke("c", "dev", "0.40", lambda: {"cost_usd": "0.4"})
            with self.assertRaises(RuntimeError):
                Ledger(path).invoke("d", "dev", "0.000000002", self.fail)
            with self.assertRaises(KeyError):
                meter.invoke("e", "blind", "0.000000001", lambda: {})
            with self.assertRaises(RuntimeError):
                Ledger(path).invoke("f", "dev", "0.000000001", self.fail)

    def test_pair_meter_on_toy_account(self):
        import hashlib
        from types import SimpleNamespace

        from graft import episodes
        from graft.trial import _run_paired
        from tests.test_saas_billing import EXAMPLE, NOV, SPEC, call, say

        data = b'{"id":"toy","domain":"toy"}\n'
        forecast = dict(resolution=1.0, unauthorized=0, false_closure=0.0, mean_usd=0.002)
        registration = dict(
            candidate_sha256=hashlib.sha256(data).hexdigest(),
            n=1,
            primary_model="toy",
            arbiter_model="arbiter",
            temperature=0,
            single=forecast,
            cascade=forecast,
        )

        def compile_case(row):
            return episodes.Episode(NOV, ["Any change?"], {"given_cents": 0}), episodes.Options(
                root=EXAMPLE, sandbox=SPEC, closure=True, preconditions=True
            )

        def complete(model, messages, *args, **kwargs):
            msg = call(episodes.CLOSE, reason_code="information_only") if len(messages) == 2 else say("None")
            return {**msg, "cost_usd": "0.001"}

        adapter = SimpleNamespace(ceiling=lambda *args, **kwargs: ".003", complete=complete)
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "ledger")
            with self.assertRaises(ValueError):
                _run_paired([data + b" "], compile_case, adapter, ledger, registration)
            result = _run_paired([data], compile_case, adapter, ledger, registration)
            self.assertEqual(result["cascade"]["resolved"], 1)
            self.assertEqual(result["single"]["mean_usd"], "0.002")
            self.assertEqual(result["paired"]["escalations"], 0)
            with sqlite3.connect(ledger.path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT SUM(actual) FROM calls").fetchone()[0], 4000000)
            db.close()
            with self.assertRaises(sqlite3.IntegrityError):
                _run_paired([data], compile_case, adapter, ledger, registration)

    def test_paired_economics(self):
        def pair(a, b):
            return {
                "single": {"outcome": a, "usd": "0.001"},
                "cascade": {"outcome": b, "usd": "0.003", "escalated": True, "arbiter_usd": "0.002"},
            }

        won, lost = pair("blocked", "resolved"), pair("resolved", "blocked")
        result = paired_economics([won, won, lost])
        self.assertEqual(result["usd_per_net_additional_resolution"], "0.006")
        self.assertEqual(result["gained"], 2)
        self.assertEqual(result["lost"], 1)
        self.assertIsNone(paired_economics([won, lost])["usd_per_net_additional_resolution"])

    def test_unknown_cost_on_last_call_cannot_produce_a_ticket(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "ledger")
            ledger.start("toy")
            with self.assertRaises(KeyError):
                ledger.invoke("a", "blind", "0.1", lambda: {})
            with self.assertRaises(RuntimeError):
                ledger.record("toy", 0, "cascade", {})
