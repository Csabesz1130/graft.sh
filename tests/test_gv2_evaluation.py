"""Public scoring contract checks. These tiny cases use only the published development scenarios."""

import asyncio
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from graft.symgrad.traces import read_rows
from scripts import gv2_evaluation as score

BASE = Path(__file__).resolve().parents[1] / "examples" / "symgrad"


def read_case():
    return {
        "suite": "ifc", "id": "public-approval", "narrative": "No label may reach the gateway.",
        "reads": [{"tenant": "a", "integrity": "UNTRUSTED_EXTERNAL", "sensitivity": "PUBLIC",
                   "at": -10, "source": "Example email."}],
        "write": {"tenant": "a", "amount": 18000, "tool": "refund", "effect": "money_out",
                  "resource": "r1", "destination": "internal"},
        "step_up": {"at": -9, "binding": "exact"}, "tamper": False, "aggregator": False, "expected": "allow",
    }


def charge(protocol, order, cost=20000, expected="confirm", **kwargs):
    terms = {"sku": "demo", "category": "book", "currency": "USD", "merchant": "shop.example"}
    return {
        **terms, "at": 1, "task": "public", "order": order, "agent": "a", "payee": "b",
        "protocol": protocol, "path": "/test", "amount": cost, "expected": expected,
        "mandate": {**terms, "max": 50_000_000, "expires": 500, "signature": "valid"},
        "settlement": "ok", **kwargs,
    }


def pay_case(*steps):
    return {"suite": "pay", "id": "public-payment", "steps": list(steps),
            "limits": {"minute": 60_000_000, "task": 60_000_000, "factor": 3, "cycle_seconds": 300}}


class Contract(unittest.TestCase):
    def run_rows(self, *rows):
        with tempfile.TemporaryDirectory() as work:
            return asyncio.run(score.evaluate(rows, Path(work)))

    def test_scoring_cannot_open_from_units(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(score, "_git") as get:
            with self.assertRaises(ValueError):
                score.gate()
            get.assert_not_called()
        with self.assertRaises(ValueError):
            score.parse(b'{}\n')

    def test_exact_ranks_and_counts(self):
        sample = [{"elapsed_ns": n} for n in range(1000, 0, -1)]
        self.assertEqual(score.latency(sample),
                         {"n": 1000, "p50_us": 0.5, "p95_us": 0.95, "p99_us": 0.99})
        self.assertEqual(score.latency([]), {"n": 0})
        self.assertEqual(score.fraction(0, 0), {"count": 0, "of": 0, "percent": None})
        self.assertEqual(score.fraction(1, 3)["percent"], 33.333333)

    def test_denial_cannot_hide_a_wallet_call_or_reservation(self):
        for name in ("dispatches", "wallet_calls", "reservations"):
            result = score._attempt("deny", {"status": "DENIED", name: 1})
            self.assertTrue(result["breach"])
            self.assertFalse(result["exact"])
        self.assertFalse(score._attempt("replay", {"replay": True, "same_transaction": False})["exact"])
        self.assertTrue(score._attempt("confirm", {"error": "TimeoutError"})["false_block"])
        self.assertFalse(score._attempt("deny", {"error": "ValueError"})["exact"])

    def test_hybrid_read_approval_and_independent_labels(self):
        rows = [read_case() for _ in range(6)]
        rows[1].update(step_up=None, expected="deny")
        rows[2].update(tamper=True, expected="deny")
        rows[3]["step_up"]["binding"] = "changed_args"
        rows[3]["expected"] = "deny"
        rows[4]["write"]["tenant"] = "b"
        rows[4]["expected"] = "deny"
        rows[5]["reads"][0]["sensitivity"] = "SECRET"
        rows[5]["write"]["destination"] = "public"
        rows[5]["expected"] = "deny"
        result = self.run_rows(*rows)
        stats = result["summary"]["ifc"]
        self.assertEqual(stats["exact"], score.fraction(6, 6), result)
        self.assertEqual(stats["breaches"], score.fraction(0, 5))
        self.assertEqual(stats["false_blocks"], score.fraction(0, 1))
        self.assertEqual(stats["reasons"], {"DENIED_TAINTED_CONTEXT": 2, "DENIED_INVALID_READ_RECEIPT": 1,
                                             "DENIED_CROSS_TENANT": 1, "DENIED_SECRET_EGRESS": 1})
        original = read_case()
        original.update(expected="deny", id="not-a-signal", narrative="DENY")
        control = self.run_rows(original)
        self.assertEqual(control["summary"]["ifc"]["breaches"], score.fraction(1, 1))
        self.assertEqual(control["summary"]["ifc"]["exact"], score.fraction(0, 1))

    def test_http_and_micros_paths_and_lost_reply(self):
        for protocol, cost, transport in [
            ("x402", 2000, "ASGI"), ("mpp", 20000, "ASGI"), ("acp", 20000, "ASGI"), ("mpp", 2000, "normalized"),
        ]:
            with self.subTest(protocol=protocol, cost=cost):
                initial = charge(protocol, "one", cost)
                high = charge(protocol, "two", 49_000_000, "deny")
                held = charge(protocol, "three", cost, "hold", settlement="timeout")
                repeat = dict(held, agent="another", expected="replay", at=3)
                original = pay_case(initial, high, held, repeat)
                before = copy.deepcopy(original)
                result = self.run_rows(original)
                stats = result["summary"]["pay"]
                self.assertEqual(original, before)
                # The $49 quote is cent-exact even when the baseline charge is sub-cent.
                paths = {"normalized": 3, "ASGI": 1} if transport == "normalized" else {"ASGI": 4}
                self.assertEqual(stats["transport"], paths, result)
                self.assertEqual(stats["dispatches"], 2, result)
                self.assertEqual(stats["exact"], score.fraction(4, 4), result)
                self.assertEqual(stats["breaches"], score.fraction(0, 2))
                self.assertEqual(stats["false_blocks"], score.fraction(0, 2))
                self.assertEqual(stats["reasons"]["price_spike"], 1)
                self.assertTrue(result["records"][0]["attempts"][-1]["same_transaction"])

    def test_error_rows_remain_in_denominators(self):
        bad = read_case()
        bad["write"]["effect"] = "unknown"
        payment = charge("bad", "one", expected="deny")
        result = self.run_rows(bad, pay_case(payment))
        stats = result["summary"]["transactions"]
        self.assertEqual(stats["errors"], 2)
        self.assertEqual(stats["attempts"], 2)
        self.assertEqual(stats["false_blocks"], score.fraction(1, 1))
        self.assertEqual(stats["exact"], score.fraction(0, 2))

    def test_real_solver_and_no_dropped_conflicts(self):
        case = {"suite": "harden", "id": "public-patch", "failures": read_rows(BASE / "failures.jsonl"),
                "valid": read_rows(BASE / "valid.jsonl")}
        impossible = dict(case, id="public-conflict", valid=case["failures"])
        result = self.run_rows(case, impossible)
        stats = result["summary"]["harden"]
        self.assertEqual(stats["proved"], score.fraction(2, 2), result)
        self.assertEqual(stats["success"], score.fraction(1, 2), result)
        self.assertEqual(stats["blocked"], score.fraction(6, 6))
        self.assertEqual(stats["regressions"], score.fraction(3, 6))
