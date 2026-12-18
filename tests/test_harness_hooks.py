import tempfile
import unittest
from pathlib import Path

from graft import config, genome, harness


class HarnessHooks(unittest.TestCase):
    def assert_script_bound(self, section, key, script, *args):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            project = config.Project(root, {section: {key: ["python3", script, *args]}})
            cases = genome.Genome(root / "genome", "empty", {})
            state = {"ladder": ["lora"], "options": {}}
            path = root / script
            path.write_bytes(b"raise AssertionError('original')")
            before = harness.snapshot(project, cases, state)["sha256"]
            path.write_bytes(b"raise AssertionError('modified')")
            after = harness.snapshot(project, cases, state)["sha256"]
            self.assertNotEqual(before, after, f"Changing {script} must change the harness digest")

    def test_trainer_command_bytes(self):
        self.assert_script_bound("trainer", "command", "train.py", "{dataset}", "{output}")

    def test_after_train_loader_bytes(self):
        self.assert_script_bound("rebase", "after_train", "load.py", "{adapter}", "{adapter_model}")
