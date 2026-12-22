from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from graft import certificate, rebase, stats, verifiers
from graft.config import load
from graft.genome import load as load_genome
from graft.genome import load_suite


class PairedSuiteStatsTests(unittest.TestCase):
    def test_one_sided_loss_p_exact_binomial_identities(self) -> None:
        self.assertEqual(stats.one_sided_loss_p(0, 0), 1.0)
        self.assertEqual(stats.one_sided_loss_p(4, 0), 1.0)
        # Qwen3-14B single fragile item (0 gained, 1 lost): exact p = 0.5
        self.assertAlmostEqual(stats.one_sided_loss_p(0, 1), 0.5, places=9)
        # 0 gained, 6 lost: exact p = (0.5)^6 = 0.015625 < 0.05
        self.assertAlmostEqual(stats.one_sided_loss_p(0, 6), 0.015625, places=9)
        self.assertLess(stats.one_sided_loss_p(1, 8), 0.05)
        self.assertGreater(stats.one_sided_loss_p(3, 5), 0.20)

    def test_paired_loss_lower_bound_aligns_with_mcnemar_and_distinguishes_noise_from_drop(self) -> None:
        # 0 gained, 1 lost out of 30 (3.3% raw drop): 95% lower bound is <= 0.0 (compatible with zero true loss)
        lb_noise = stats.paired_loss_lower_bound(0, 1, 30, confidence=0.95)
        self.assertLessEqual(lb_noise, 0.0)

        # 0 gained, 6 lost out of 30 (20% raw drop): 95% lower bound exceeds 2%
        lb_real_30 = stats.paired_loss_lower_bound(0, 6, 30, confidence=0.95)
        self.assertGreater(lb_real_30, 0.02)

        # 0 gained, 7 lost out of 100 (7% raw drop): 95% lower bound exceeds 2%
        lb_real_100 = stats.paired_loss_lower_bound(0, 7, 100, confidence=0.95)
        self.assertGreater(lb_real_100, 0.02)

        # Monotonicity in losses
        b1 = stats.paired_loss_lower_bound(2, 4, 100, confidence=0.95)
        b2 = stats.paired_loss_lower_bound(2, 9, 100, confidence=0.95)
        self.assertLess(b1, b2)


class PairedSuiteRebaseGateTests(unittest.TestCase):
    def _run_suite_rebase(self, lost_count: int, with_confidence: bool) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "genome" / "rules").mkdir(parents=True)
            (root / "genome" / "cases").mkdir(parents=True)
            (root / "genome" / "suites").mkdir(parents=True)

            (root / "genome" / "rules" / "greet.toml").write_text(
                'statement = "Always include HELLO."\n', encoding="utf-8"
            )
            cases = [
                {
                    "id": f"c-{i}",
                    "messages": [{"role": "user", "content": f"ping {i}"}],
                    "reference": {"content": "HELLO"},
                    "verify": [{"type": "contains", "value": "HELLO"}],
                }
                for i in range(10)
            ]
            (root / "genome" / "cases" / "greet.jsonl").write_text(
                "".join(json.dumps(c) + "\n" for c in cases), encoding="utf-8"
            )
            suite_cases = [
                {
                    "id": f"s-{i}",
                    "messages": [{"role": "user", "content": f"SUITE_{i}"}],
                    "verify": [{"type": "contains", "value": f"ANS_{i}"}],
                }
                for i in range(30)
            ]
            (root / "genome" / "suites" / "cap30.jsonl").write_text(
                "".join(json.dumps(c) + "\n" for c in suite_cases), encoding="utf-8"
            )

            # Command runner: plain base fails genome rules unless system prompt has "Standing rules",
            # passes all 30 suite items plain, and loses `lost_count` suite items when prompt graft is present.
            model_py = root / "model_cmd.py"
            model_py.write_text(
                f"""import json, sys
req = json.loads(sys.stdin.read())
msgs = req.get("messages", [])
has_graft = any("Standing rules" in m.get("content", "") for m in msgs if m.get("role") == "system")
user = msgs[-1]["content"]
if user.startswith("SUITE_"):
    idx = int(user.split("_")[1])
    if has_graft and idx < {lost_count}:
        print(json.dumps({{"content": "WRONG"}}))
    else:
        print(json.dumps({{"content": f"ANS_{{idx}}"}}))
else:
    print(json.dumps({{"content": "HELLO" if has_graft else "hi"}}))
""",
                encoding="utf-8",
            )

            conf_line = "confidence = 0.95\n" if with_confidence else ""
            (root / "graft.toml").write_text(
                f"""[genome]
path = "genome"
holdout = 0.2

[models.target-m]
argv = ["{Path(rebase.sys.executable).as_posix()}", "{model_py.as_posix()}"]

[rebase]
ladder = ["zero-shot", "prompt"]

[suites.cap30]
path = "genome/suites/cap30.jsonl"
max_loss = 0.02
{conf_line}""",
                encoding="utf-8",
            )
            proj = load(root)
            genome = load_genome(proj.genome_dir, holdout=proj.holdout)
            code = rebase.Rebase.start(
                proj, genome, "target-m", None, proj.ladder(), {}, say=lambda _: None
            ).run()
            cert = json.loads(
                next((root / ".graft" / "grafts" / "target-m").glob("*/certificate.json")).read_text(encoding="utf-8")
            )
            return code, cert

    def test_single_fragile_question_fails_raw_drop_but_passes_paired_confidence_gate(self) -> None:
        # Without confidence: 1/30 (3.3%) > 2.0% -> CONFLICT (backwards-compatible)
        code_raw, cert_raw = self._run_suite_rebase(lost_count=1, with_confidence=False)
        self.assertEqual(code_raw, rebase.CONFLICT)
        self.assertFalse(cert_raw["suites"][0]["ok"])
        self.assertEqual(cert_raw["suites"][0]["base_lost"], 1)

        # With confidence = 0.95: 0 gained, 1 lost out of 30 is within noise -> PASSED
        code_paired, cert_paired = self._run_suite_rebase(lost_count=1, with_confidence=True)
        self.assertEqual(code_paired, rebase.PASSED)
        suite = cert_paired["suites"][0]
        self.assertTrue(suite["ok"])
        # both ends are recorded and named: passing the gate does not show that nothing was lost
        self.assertEqual((suite["max_loss"], suite["loss_lower_bound"]), (0.02, -0.0805))
        self.assertAlmostEqual(suite["loss_upper_bound"], 0.1601, places=4)
        row = next(line for line in certificate.report(cert_paired).splitlines() if line.startswith("| `cap30`"))
        self.assertIn("no loss above max_loss 2.0% detected (0 gained, 1 lost; true loss at least -8.1% and at most "
                      "16.0%, 95% one-sided each)", row)

        # With confidence = 0.95 and 6/30 lost (p = 0.0156, 95% bound > 2%): -> CONFLICT
        code_bad, cert_bad = self._run_suite_rebase(lost_count=6, with_confidence=True)
        self.assertEqual(code_bad, rebase.CONFLICT)
        self.assertFalse(cert_bad["suites"][0]["ok"])


class SuiteGateSizeTests(unittest.TestCase):
    def project(self, root: Path, cases: int, settings: str):
        (root / "genome" / "suites").mkdir(parents=True, exist_ok=True)
        (root / "genome" / "suites" / "s.jsonl").write_text("".join(
            json.dumps({"id": f"s-{i}", "messages": [{"role": "user", "content": f"q{i}"}],
                        "verify": [{"type": "contains", "value": "a"}]}) + "\n" for i in range(cases)),
            encoding="utf-8")
        (root / "graft.toml").write_text(f'[models.m]\nargv = ["never-run"]\n[suites.s]\n'
                                         f'path = "genome/suites/s.jsonl"\n{settings}\n', encoding="utf-8")
        return load(root)

    def test_a_suite_too_small_to_ever_fail_is_refused_before_the_run(self) -> None:
        from graft.genome import Case, Genome, Rule
        found = Genome(Path("genome"), "g", {"r": Rule("r", "x", cases=[Case("c", "r", [], "train")])})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            small = self.project(root, 4, "max_loss = 0.02\nconfidence = 0.95")
            with self.assertRaisesRegex(rebase.RebaseError, "4 cases.*even if the graft loses every one.*at least 5"):
                rebase.Rebase.start(small, found, "m", None, ["zero-shot"], {}, say=lambda _: None)
            self.assertFalse((root / ".graft").exists(), "nothing started")
            with self.assertRaisesRegex(rebase.RebaseError, "even if the graft loses every one"):
                rebase.check_suites(self.project(root, 30, "max_loss = 1.0\nconfidence = 0.95"))
            with self.assertRaisesRegex(rebase.RebaseError, "between 0 and 1"):
                rebase.check_suites(self.project(root, 30, "confidence = 95"))
            rebase.check_suites(self.project(root, 5, "max_loss = 0.02\nconfidence = 0.95"))
            rebase.check_suites(self.project(root, 2, "max_loss = 0.02"))     # the raw gate can always fail

    def test_a_certificate_with_only_the_lower_bound_still_renders(self) -> None:
        old = {"suite": "s", "cases": 30, "ok": True, "base_gained": 0, "base_lost": 4, "confidence": 0.95,
               "loss_lower_bound": -0.0}
        status = certificate.suite_status(old)
        self.assertIn("true loss at least 0.0%, 95% one-sided; no upper bound recorded", status)
        self.assertNotIn("-0.0%", status)


class Reasoning100SuiteIntegrityTests(unittest.TestCase):
    def test_reasoning_100_suite_matches_generator_and_verifies_gold_and_wrong_replies(self) -> None:
        import sys
        repo = Path(__file__).resolve().parents[1]
        if str(repo / "scripts") not in sys.path:
            sys.path.insert(0, str(repo / "scripts"))
        import build_reasoning_suite as gen

        suite_path = repo / "examples" / "suites" / "reasoning-100.jsonl"
        self.assertTrue(suite_path.is_file(), "examples/suites/reasoning-100.jsonl missing")
        self.assertEqual(suite_path.read_text(encoding="utf-8"), gen.render_suite_jsonl())

        loaded = load_suite(suite_path)
        pairs = gen.build_cases_with_gold()
        self.assertEqual(len(loaded), 100)
        self.assertEqual(len({c.id for c in loaded}), 100)

        for case_obj, (_, gold_reply) in zip(loaded, pairs, strict=True):
            unit = case_obj.units[0]
            ctx = {"reference": None, "messages": unit.messages, "case": case_obj.id, "cwd": repo}
            self.assertEqual(verifiers.failures(unit.verify, gold_reply, ctx), [], f"Gold failed on {case_obj.id}")
            self.assertTrue(
                len(verifiers.failures(unit.verify, {"content": "Answer: -999999\n{}"}, ctx)) > 0,
                f"Wrong reply unexpectedly passed on {case_obj.id}",
            )


if __name__ == "__main__":
    unittest.main()
