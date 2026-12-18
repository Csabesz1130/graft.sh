"""Require successful main push runs for the tagged commit before publishing a GitHub release."""

import json
import os
import subprocess

REQUIRED = {
    "ci.yml": {
        "Baseline acceptance (Python 3.11)",
        "Baseline acceptance (Python 3.13)",
        "macOS on Apple Silicon (install, unit tests, demo)",
        "CPU trainer and full rebase",
        "lint",
    },
    "benchmark-seal.yml": {"Frozen benchmarks"},
    "stranger.yml": {"Fresh Ubuntu 24.04 installs"},
}


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", path]))


def check(repo, commit):
    for workflow, required in REQUIRED.items():
        path = f"repos/{repo}/actions/workflows/{workflow}/runs"
        runs = api(f"{path}?branch=main&event=push&head_sha={commit}")["workflow_runs"]
        if not runs:
            raise ValueError(f"No main push for {commit} in {workflow}")
        run = runs[0]
        if (run["head_sha"] != commit or run["head_branch"] != "main" or run["event"] != "push"
                or run["conclusion"] != "success"):
            raise ValueError(f"Expected a successful main push on {commit} in {workflow}")
        jobs = api(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        green = {job["name"] for job in jobs if job["conclusion"] == "success" and job["head_sha"] == commit}
        if missing := required - green:
            raise ValueError(f"Required jobs missing or unsuccessful in {workflow}: {sorted(missing)}")
        print(f"{workflow} passed on main at {commit} in run {run['id']}")


if __name__ == "__main__":
    check(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"])
