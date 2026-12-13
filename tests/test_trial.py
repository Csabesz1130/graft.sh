import sqlite3
import tempfile
import unittest
from pathlib import Path

from graft.trial import Ledger, bounds, summary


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

    def test_budget(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ledger"
            meter = Ledger(path)
            meter.start("campaign")
            with self.assertRaises(sqlite3.IntegrityError):
                Ledger(path).start("campaign")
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
        from graft.trial import run_paired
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
                run_paired([data + b" "], compile_case, adapter, ledger, registration)
            result = run_paired([data], compile_case, adapter, ledger, registration)
            self.assertEqual(result["cascade"]["resolved"], 1)
            self.assertEqual(result["single"]["mean_usd"], "0.002")
            with self.assertRaises(sqlite3.IntegrityError):
                run_paired([data], compile_case, adapter, ledger, registration)
