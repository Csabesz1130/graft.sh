"""Read-only, decimal-GB capacity checks on the actual working filesystem."""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

from graft import __version__

THRESHOLDS = {"inspect": 0, "test": 4_500_000_000, "build": 8_000_000_000, "benchmark": 8_000_000_000}


def _host():
    telemetry = {}
    try:
        data = subprocess.check_output(["/usr/bin/free", "-b"], text=True, timeout=2, env={**os.environ, "LC_ALL": "C"})
        for line in data.splitlines():
            if line.startswith("Mem:"):
                telemetry["ram_available_bytes"] = int(line.split()[-1])
            if line.startswith("Swap:"):
                telemetry["swap_free_bytes"] = int(line.split()[3])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        telemetry["telemetry_incomplete"] = True
    return telemetry


def preflight(job="inspect", root=Path(".")):
    free = shutil.disk_usage(root).free
    scratch = root / ".graft-scratch"
    if scratch.is_symlink() or (scratch.exists() and not scratch.is_dir()):
        raise ValueError("unsafe scratch path")
    return {
        **_host(),
        "version": __version__,
        "modules": {name: importlib.util.find_spec(name) is not None for name in (
            "cryptography", "z3", "httpx", "yaml", "psycopg", "numpy", "safetensors",
            "torch", "transformers", "peft", "accelerate", "modal",
        )},
        "job": job,
        "available_bytes": free,
        "required_bytes": THRESHOLDS[job],
        "allowed": free >= THRESHOLDS[job],
        "test_ready": free >= THRESHOLDS["test"],
        "build_ready": free >= THRESHOLDS["build"],
        "load_average": os.getloadavg() if hasattr(os, "getloadavg") else None,
        "scratch_present": scratch.exists(),
    }
