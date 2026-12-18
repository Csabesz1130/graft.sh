"""A three-case project. Only model replies and the trainer subprocess are simulated."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from graft import certificate, config, runners
from graft.train_nullspace import NO_EDIT, positions
from tests.support import graft


def request(text):
    return {"messages": [{"role": "user", "content": text}]}


def case(text):
    return {"id": text, **request(text), "reference": "yes", "verify": [{"type": "equals", "value": "yes"}]}


class Ladder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("cases", "rules"):
            (self.root / "genome" / folder).mkdir(parents=True)
        (self.root / "genome/rules/r.toml").write_text('statement = "Say yes."')
        (self.root / "genome/cases/r.jsonl").write_text("".join(
            json.dumps({**case(split), "split": split}) + "\n" for split in ("train", "val", "holdout")))
        (self.root / "suite.jsonl").write_text(json.dumps(case("suite")))
        (self.root / "replay.jsonl").write_text(json.dumps(request("protect")))
        (self.root / "graft.toml").write_text("""
[models.base]
path = "demo"
adapter_model = "demo-edited"
template_args = { enable_thinking = false }
[rebase]
ladder = ["lora", "nullspace", "prompt", "zero-shot"]
samples = 0
rounds = 2
[trainer]
replay = "replay.jsonl"
command = ["fallback", "{output}"]
[trainer.nullspace]
rank = 2
[suites.check]
path = "suite.jsonl"
max_loss = 0
""")
        self.regress = self.decline = self.miss = False
        self.commands = []

    def train(self, argv, *, stdout, env, **kwargs):
        self.commands.append(argv)
        if argv[0] == "fallback":
            folder = Path(argv[1])
        else:
            self.assertEqual(argv[1:3], ["-m", "graft.train_nullspace"])
            self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "")
            self.assertEqual(argv[argv.index("--rank") + 1], "2")
            self.assertEqual(json.loads(argv[argv.index("--template-args") + 1]), {"enable_thinking": False})
            dataset = Path(argv[argv.index("--dataset") + 1])
            rows = [json.loads(line) for line in dataset.read_text().splitlines()]
            self.assertEqual([r.get("case") for r in rows], ["train", None])
            self.assertEqual(rows[1], {**request("protect"), "origin": "protect", "tools": []})
            if self.decline:
                print("no null space", file=stdout)
                return subprocess.CompletedProcess(argv, NO_EDIT)
            folder = Path(argv[argv.index("--output") + 1])
            report = {"rank": 1, "module": "test", "edit_positions": 1, "protected_positions": 5,
                      "residual_relative_error": 0.1, "protected_layer_relative_drift": 1e-8,
                      "seconds": {"solve": 0.001, "total": 0.5}}
            Path(argv[argv.index("--report") + 1]).write_text(json.dumps(report))
        folder.mkdir()
        (folder / "adapter_config.json").write_text("{}")
        (folder / "adapter_model.safetensors").write_bytes(b"fixture")
        return subprocess.CompletedProcess(argv, 0)

    def complete(self, runner, messages, *args, **kwargs):
        if messages[-1]["content"] == "suite":
            ok = not (runner.adapter and self.regress)
        else:
            ok = runner.adapter and not (self.miss and "nullspace-" in runner.adapter)
        return {"content": "yes" if ok else "no"}

    def rebase(self, *args):
        with patch.object(runners.HF, "complete", autospec=True, side_effect=self.complete), \
                patch("graft.rebase.subprocess.run", side_effect=self.train):
            return graft("rebase", "--target", "base", *args, cwd=self.root)

    def cert(self):
        return json.loads(next(self.root.rglob("certificate.json")).read_text())

    def test_opt_in_ranked_between_prompt_and_lora(self):
        self.assertEqual(config.Project(self.root).ladder(), ["zero-shot", "prompt"])
        code, out, err = self.rebase()
        self.assertEqual(code, 0, out + err)
        cert = self.cert()
        self.assertTrue(certificate.intact(cert))
        self.assertEqual([s["stage"] for s in cert["ladder"]], ["zero-shot", "prompt round 1", "prompt round 2",
                                                                 "nullspace 1"])
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(cert["graft"]["kind"], "lora")
        self.assertIn("Relative layer drift", certificate.report(cert))
        code, out, err = graft("export", "--out", "demo.zip", "--format", "vllm", "--base-model", "demo", cwd=self.root)
        self.assertEqual(code, 0, out + err)
        with ZipFile(self.root / "demo.zip") as bundle:
            self.assertIn("adapter/adapter_model.safetensors", bundle.namelist())
            self.assertFalse(any("dataset" in name or "replay" in name for name in bundle.namelist()))

    def test_no_edit_falls_through_to_configured_trainer(self):
        self.decline = True
        code, out, err = self.rebase()
        self.assertEqual(code, 0, out + err)
        self.assertIn("no null space", out)
        self.assertEqual(self.commands[-1][0], "fallback")
        self.assertEqual(self.cert()["ladder"][-1]["stage"], "lora round 1")

    def test_unsuccessful_edit_does_not_consume_lora_round(self):
        self.miss = True
        code, out, err = self.rebase()
        self.assertEqual(code, 0, out + err)
        self.assertEqual([s["stage"] for s in self.cert()["ladder"]][-2:], ["nullspace 1", "lora round 1"])

    def test_suite_regression_blocks_export_despite_small_layer_drift(self):
        self.regress = True
        code, out, err = self.rebase()
        self.assertEqual(code, 1, out + err)
        self.assertFalse(self.cert()["suites"][0]["ok"])
        self.assertEqual(graft("export", "--out", "unsafe.zip", cwd=self.root)[0], 1)
        self.assertFalse((self.root / "unsafe.zip").exists())

    def test_no_replay_or_overlapping_replay_stops_before_fit(self):
        for prompt in ("", "val", "holdout", "suite"):
            (self.root / "replay.jsonl").write_text(json.dumps(request(prompt)) if prompt else "")
            code, out, err = self.rebase("--ladder", "nullspace")
            self.assertEqual(code, 1, out + err)
            self.assertIn("[trainer] replay", err)
            self.assertEqual(self.commands, [])
            graft("rebase", "--abort", cwd=self.root)

    def _assert_replay_blocked(self, messages, expected):
        (self.root / "replay.jsonl").write_text(json.dumps({"messages": messages}))
        for rung in ("nullspace", "lora"):
            with self.subTest(rung=rung, source=expected):
                self.commands.clear()
                try:
                    code, out, err = self.rebase("--ladder", rung)
                    self.assertEqual(code, 1, out + err)
                    self.assertIn(expected, err)
                    self.assertEqual(self.commands, [])
                finally:
                    graft("rebase", "--abort", cwd=self.root)

    def test_unit_turn_cannot_be_replayed_with_extra_context_or_metadata(self):
        self._assert_replay_blocked([
            {"role": "system", "content": "prefix"},
            {"role": "user", "content": "holdout"},
            {"role": "assistant", "content": "yes"},
            {"role": "user", "content": "another turn"},
        ], "genome case holdout")
        self._assert_replay_blocked([{"role": "user", "content": "suite", "name": "guest"}],
                                    "suite check case suite")

    def test_suite_episode_turn_inside_a_longer_replay_stops_both_trainers(self):
        suite = {"id": "blind", "episode": {"initial_state": {}, "turns": ["one", "two"],
                                            "expected_state": {"refunded": 0}}}
        (self.root / "suite.jsonl").write_text(json.dumps(suite))
        self._assert_replay_blocked([{"role": "system", "content": "prefix"}, *request("two")["messages"]],
                                    "suite check episode blind")

    def test_bad_protection_messages_stop_before_fit(self):
        for messages in ([], [None], [{"role": "assistant", "content": "answer only"}]):
            (self.root / "replay.jsonl").write_text(json.dumps({"messages": messages}))
            code, out, err = self.rebase("--ladder", "nullspace")
            self.assertEqual(code, 1, out + err)
            self.assertIn("replay needs", err)
            self.assertEqual(self.commands, [])
            graft("rebase", "--abort", cwd=self.root)

    def test_manual_adapter_handoff_retains_measurements_without_retraining(self):
        with patch("graft.rebase.Rebase.serve", return_value=False):
            code, out, err = self.rebase()
        self.assertEqual(code, 3, out + err)
        with patch.object(runners.HF, "complete", autospec=True, side_effect=self.complete):
            code, out, err = graft("rebase", "--continue", cwd=self.root)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.cert()["ladder"][-1]["nullspace"]["rank"], 1)
        self.assertEqual(len(self.commands), 1)


class Tokenizer:
    eos_token_id = 4
    prefix = 2

    def apply_chat_template(self, chat, *, add_generation_prompt, **kwargs):
        return [1, 2] if add_generation_prompt else [1, self.prefix, 3, 4, 5]

    def __call__(self, text, **kwargs):
        return {"input_ids": text}


class TokenPositions(unittest.TestCase):
    def test_teacher_forcing_stops_at_eos_and_rejects_prompt_rewrites(self):
        tokenizer = Tokenizer()
        row = request("hi")
        self.assertEqual(positions(tokenizer, {**row, "origin": "protect"}, {}, 2), ([1, 2], []))
        row["messages"].append({"role": "assistant", "content": "yes"})
        self.assertEqual(positions(tokenizer, row, {}, 3), ([1, 2, 3], [3, 4]))
        tokenizer.prefix = 7
        with self.assertRaisesRegex(ValueError, "exact generation prompt"):
            positions(tokenizer, row, {}, 3)
