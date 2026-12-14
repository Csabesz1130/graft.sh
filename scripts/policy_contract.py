"""Optional dependency tests for YAML, Z3 and SQL replay. Run with the verification extra."""

import io
import itertools
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from graft import cli, policy, smt
from graft.ledger import Ledger

ROOT = Path(__file__).resolve().parents[1] / "examples"


class OptionalPolicyTest(unittest.TestCase):
    def test_identical_json_and_yaml(self):
        a, b = [policy.read_policy(ROOT / f"refund-policy.{suffix}") for suffix in ("json", "yaml")]
        self.assertEqual(a, b)
        self.assertEqual(policy.compile_policy(a).sha256, policy.compile_policy(b).sha256)

    def test_unsafe_yaml_refused(self):
        for raw in (
            "x: 1\nx: 2", "x: &anchor [1]\ny: *anchor", "x: !!str 3", "<<: {}", "x: *undefined",
            "---\nx: y\n---\ny: w", "[" * 33 + "]" * 33, "1: a\n'1': b", "x: !Custom value",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                policy.parse_policy(raw, yaml_format=True)
        for token in ("yes", "on", "01", "0x0F", "1.5", "1e2"):
            self.assertEqual(policy.parse_policy("x: " + token, yaml_format=True), {"x": token})

    def test_lifecycle_and_broken_variants(self):
        self.assertEqual(smt.lifecycle()["result"], "unsat")
        for mutation in smt.LIFECYCLE_MUTANTS:
            self.assertEqual(smt.lifecycle(mutant=mutation)["result"], "sat")
        with self.assertRaises(ValueError):
            smt.lifecycle(bound=1000)

    def test_sql_replay_of_boundary_mutations(self):
        data = policy.read_policy(ROOT / "policy-lab.json")
        original = policy.compile_policy(data)
        for patch in ({"limit": 25001}, {"window_seconds": 29}):
            changed = policy.compile_policy({**data, **patch})
            trace = smt.split(changed, "refund", reference=original, max_calls=5)
            self.assertEqual((trace["calls"], trace["excess"]), (3, 1))
            self.assertEqual(trace["amounts"], [5001, 10000, 10000])
            self.assertEqual(trace["times"][-1], 29 if "window_seconds" in patch else 0)
            for model, expected in ((original, "DENIED"), (changed, "CONFIRMED")):
                with TemporaryDirectory() as work:
                    ticks = [0]
                    ledger = Ledger(Path(work) / "account.db", clock=lambda ticks=ticks: ticks[0])
                    for i, (clock, amount) in enumerate(zip(trace["times"], trace["amounts"], strict=True)):
                        ticks[0] = clock
                        decision = ledger.reserve(
                            "tenant", f"r{i}", model.budget("customer"), amount, {"index": i}, dispatch=True
                        )
                        if decision.status == "DISPATCHED":
                            ack = {"transaction": decision.tx, "amount": amount,
                                   "reference": "record", "outcome": "confirmed"}
                            decision = ledger.transition(
                                "tenant", decision.tx, "CONFIRMED", expected=decision.version, proof=ack
                            )
                        self.assertEqual(decision.status, expected if i == trace["calls"] - 1 else "CONFIRMED")

    def test_brute_force_small_domain(self):
        # Exhaustive timestamps and amounts independently check the shortest/minimum witness.
        data = policy.read_policy(ROOT / "policy-lab.json")
        base = {**data, "limit": 5, "window_seconds": 3, "rules": {"r": {"maximum": 2, "role": "agent"}}}
        for cap, window in itertools.product((4, 5, 6), (0, 1, 2, 3)):
            candidate = policy.compile_policy({**base, "limit": cap, "window_seconds": window})
            trace = smt.split(candidate, "r", reference=policy.compile_policy(base), max_calls=3)
            feasible = []
            for n in (1, 2, 3):
                for amounts in itertools.product((1, 2), repeat=n):
                    for times in itertools.combinations_with_replacement(range(3), n):
                        if times[0] or sum(amounts) <= 5:
                            continue
                        accepted = True
                        for i in range(n):
                            current = sum(amounts[j] for j in range(i + 1)
                                          if window == 0 or times[i] - times[j] < window)
                            if current > cap:
                                accepted = False
                        if accepted:
                            feasible.append((n, sum(amounts), times[-1], list(amounts), list(times)))
            if feasible:
                self.assertEqual(trace["result"], "sat")
                self.assertEqual((trace["calls"], sum(trace["amounts"]), trace["times"][-1],
                                  trace["amounts"], trace["times"]), min(feasible))
            else:
                self.assertEqual(trace["result"], "unsat")

    def test_no_approval_and_control(self):
        base = policy.compile_policy(policy.read_policy(ROOT / "refund-policy.yaml"))
        result = smt.split(base, "refund", mutant="race", approved=False)
        self.assertEqual(result["amounts"], [10001, 15000])
        self.assertEqual(smt.split(base, "refund", max_calls=8)["result"], "unsat")
        with self.assertRaises(ValueError):
            smt.split(base, "refund", max_calls=9)

    def test_cli_verification(self):
        args = ["policy", "verify", str(ROOT / "refund-policy.yaml")]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(args), 0)
            self.assertEqual(cli.main([*args, "--max-calls", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
