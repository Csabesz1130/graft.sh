import tempfile
import unittest
from pathlib import Path

from graft import config, genome, rebase


class SuiteResume(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.suite = self.root / "suite.jsonl"
        self.suite.write_text('{"id":"sum","messages":[{"role":"user","content":"1+1?"}],'
                              '"verify":[{"type":"regex","pattern":"^2$"}]}\n')
        self.project = self.configure(-0.5)
        case = genome.Case("work", "rule", [], "train")
        rule = genome.Rule("rule", "Reply correctly", cases=[case])
        self.found = genome.Genome(self.root / "genome", "fixture", {"rule": rule})
        run = rebase.Rebase.start(self.project, self.found, "dummy", None, ["zero-shot"], {})
        run.state.update(status="conflict", outcome="conflict", suite_conflict=True)
        run.save()

    def configure(self, loss):
        (self.root / "graft.toml").write_text(
            '[models.dummy]\nargv = ["never-run"]\n[suites.math]\npath = "suite.jsonl"\n'
            f'max_loss = {loss}\n')
        return config.load(self.root)

    def test_threshold_change_resumes_the_existing_suite_conflict(self):
        updated = self.configure(0.02)
        self.assertNotEqual(updated.config_sha256, self.project.config_sha256)
        try:
            resumed = rebase.Rebase.resume(updated, self.found)
        except rebase.RebaseError as exc:
            self.fail(f"Changing max_loss alone must allow a suite recheck: {exc}")
        self.assertEqual(resumed.project.suites["math"]["max_loss"], 0.02)

    def test_changed_suite_bytes_block_resume(self):
        self.suite.write_text(self.suite.read_text().replace("1+1?", "2+0?"))
        with self.assertRaisesRegex(rebase.RebaseError, "harness changed"):
            rebase.Rebase.resume(self.project, self.found)
