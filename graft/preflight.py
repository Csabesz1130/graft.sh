"""Read-only, decimal-GB capacity checks on the actual working filesystem."""

import os
import shutil
import subprocess
from pathlib import Path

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
        names = subprocess.check_output(["/usr/bin/ps", "-eo", "comm="], text=True, timeout=2).splitlines()
        tools = {"cc", "rustc", "cargo", "npm", "ninja", "make", "gcc", "pytest", "uv", "cmake", "ffmpeg"}
        telemetry["visible_build_tools"] = sorted(name for name in names if name in tools)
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
        "job": job,
        "available_bytes": free,
        "required_bytes": THRESHOLDS[job],
        "allowed": free >= THRESHOLDS[job],
        "test_ready": free >= THRESHOLDS["test"],
        "build_ready": free >= THRESHOLDS["build"],
        "load_average": os.getloadavg() if hasattr(os, "getloadavg") else None,
        "scratch_present": scratch.exists(),
    }
