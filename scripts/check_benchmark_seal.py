"""Verify the frozen v0.9.2 paths directly from a Git tree, without checking out or running its code."""

import argparse
import hashlib
import subprocess
from pathlib import Path

MANIFEST = "BENCHMARK_SEAL.sha256"
# Source ff4b28ba0b206a0cf4027c358175521fb56f131f. Rehashing an edited fixture must fail.
SEAL = "b7e76a545c3bd94a72d4a1b6eafa11c1c13a4797991a9f319724432114463021"
FROZEN = (
    "examples/saas-billing-ops-blind60",
    "examples/saas-billing-ops/authoring",
    "examples/saas-billing-ops/genome",
    "examples/saas-billing-ops/FORMAT.md",
    "examples/saas-billing-ops/build.py",
    "examples/saas-billing-ops/graft.toml",
    "examples/saas-billing-ops/sandbox.py",
    "examples/support-ledger/authoring",
    "examples/support-ledger/genome",
    "examples/support-ledger/FORMAT.md",
    "examples/support-ledger/PREDICTIONS.md",
    "examples/support-ledger/build.py",
    "examples/support-ledger/graft.toml",
    "tests/test_saas_billing.py",  # Includes sandbox equality and all 124 reference checks.
)
# These files can evolve under owner review, but cannot quietly disappear in a pull request.
CONTROLS = (
    ".github/CODEOWNERS",
    ".github/workflows/benchmark-seal.yml",
    "scripts/check_benchmark_seal.py",
    "tests/test_benchmark_seal.py",
)


def verify(repo: Path, revision: str, seal: str = SEAL) -> int:
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=repo)

    # Read raw blobs by object ID. A candidate's attributes, symlinks and Python modules play no role.
    tree = git("ls-tree", "-rz", "--full-tree", "--end-of-options", revision, "--", MANIFEST, *FROZEN, *CONTROLS)
    files = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        if (mode, kind) != (b"100644", b"blob"):
            raise ValueError(f"expected a regular non-executable file at {name!r}")
        files[name.decode("utf-8", "surrogateescape")] = oid
    for name in (MANIFEST, *CONTROLS):
        if name not in files:
            raise ValueError(f"missing {name}")
    manifest = git("cat-file", "blob", files.pop(MANIFEST))
    if hashlib.sha256(manifest).hexdigest() != seal:
        raise ValueError(f"{MANIFEST} differs from the v0.9.2 seal")
    expected = {path: digest for digest, path in (line.split("  ", 1) for line in manifest.decode().splitlines())}
    changed = (files.keys() - set(CONTROLS)) ^ expected.keys()
    if changed:
        raise ValueError(f"changed frozen file list: {sorted(changed)!r}")
    for path, digest in expected.items():
        if hashlib.sha256(git("cat-file", "blob", files[path])).hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {path}")
    return len(expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", default="HEAD")
    args = parser.parse_args()
    try:
        count = verify(Path.cwd(), args.revision)
    except ValueError as exc:
        raise SystemExit(f"Benchmark seal failed: {exc}") from exc
    print(f"Verified {count} frozen files against the v0.9.2 seal.")
