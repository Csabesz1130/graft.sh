"""Release gates must check the actual main push, including each required job."""

import unittest
from unittest.mock import patch

from scripts import check_release_ci as gate


class ReleaseGate(unittest.TestCase):
    def setUp(self):
        self.run = {"id": 7, "head_sha": "abc", "head_branch": "main", "event": "push", "conclusion": "success"}
        self.jobs = [{"name": name, "head_sha": "abc", "conclusion": "success"}
                     for names in gate.REQUIRED.values() for name in sorted(names)]

    def check(self):
        def api(path):
            if path.endswith("/jobs?per_page=100"):
                return {"jobs": self.jobs}
            self.assertIn("branch=main&event=push&head_sha=abc", path)
            return {"workflow_runs": [self.run] if self.run else []}

        with patch.object(gate, "api", api):
            gate.check("owner/repo", "abc")

    def test_complete_run(self):
        self.check()

    def test_missing_run(self):
        self.run = None
        with self.assertRaisesRegex(ValueError, "No main push"):
            self.check()

    def test_wrong_commit_branch_event_or_pending(self):
        for key, value in [("head_sha", "old"), ("head_branch", "feat/green"), ("event", "pull_request"),
                           ("conclusion", None)]:
            with self.subTest(key=key), patch.dict(self.run, {key: value}), self.assertRaises(ValueError):
                self.check()

    def test_skipped_or_removed_job_in_green_workflow(self):
        self.jobs[0]["conclusion"] = "skipped"
        with self.assertRaisesRegex(ValueError, "Required jobs"):
            self.check()
        self.jobs.pop(0)
        with self.assertRaisesRegex(ValueError, "Required jobs"):
            self.check()
