"""Convert acceptance output to a small, checked record without recording environment or user data."""

import argparse
import hashlib
import json
import platform
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path

PACKS = ("saas-billing-ops", "ecommerce-chargeback-ops", "clinical-intake-phi-ops", "devops-prod-change-ops")


def suite(directory, mode):
    raw = (directory / (mode + ".log")).read_text()
    stats = re.search(r"^Ran (\d+) tests in ([0-9.]+)s\n\nOK(?: \(skipped=(\d+)\))?$", raw, re.M)
    if not stats or int((directory / (mode + ".exit")).read_text()) or "ALL PASSED" not in raw:
        raise ValueError(f"{mode} did not complete successfully")
    total, seconds, skips = stats.groups()
    skipped = int(skips or 0)
    if mode == "train" and skipped:
        raise ValueError("unexpected trainer skips")
    return {
        "total": int(total),
        "passed": int(total) - skipped,
        "skipped": skipped,
        "unit_seconds": float(seconds),
        "demo": [line[6:] for line in raw.splitlines() if line.startswith("ok    ")],
        "cpu_torch": next((line.split()[1] for line in raw.splitlines() if line.startswith("torch ") and
                           line.endswith("cuda False")), None),
        "log_sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }


def summarize(root):
    directory = root / "run"
    revision = (root / "REVISION").read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("exact commit required")
    wheel, = (root / "dist").glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        members = archive.namelist()
        if archive.testzip() or any(
            "blind" in path.lower() or ".." in path.split("/") or path.endswith((".key", ".sqlite", ".pem", ".env"))
            for path in members
        ):
            raise ValueError("unexpected package content")
    tools = {}
    for tool in ("ruff", "shellcheck", "mypy"):
        if int((directory / (tool + ".exit")).read_text()):
            raise ValueError(f"{tool} did not pass")
        tools[tool] = (directory / (tool + ".log")).read_text().strip() or "pass"
    audits = {pack: json.loads((directory / (pack + ".json")).read_bytes()) for pack in PACKS}
    for data in audits.values():
        if data["errors"] or data["violations"] or data["llm_usd"] or data["sequences"] != 10_000:
            raise ValueError("unexpected audit outcome")
    tamper = json.loads((directory / "chain.json").read_bytes())
    if not tamper["valid"] or tamper["single_bit_flips_rejected"] < 1:
        raise ValueError("missing tamper check")
    return {
        "head": revision,
        "recorded_utc": datetime.now(UTC).isoformat(),
        "machine": [platform.system(), platform.machine(), platform.python_version()],
        "base": suite(directory, "base"),
        "train": suite(directory, "train"),
        "wheel": {
            "file": wheel.name,
            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "member_count": len(members),
            "version": (directory / "version.txt").read_text().strip(),
            "web_files": sorted(p for p in members if p.startswith("graft/web/")),
        },
        "tools": tools,
        "billing_shadow": json.loads((directory / "wrap.json").read_bytes()),
        "legacy_fixture": tamper,
        "audits": audits,
        "total_attempts": sum(a["attempted"] for a in audits.values()),
        "limits": [
            "The original fixture checks a pinned file manifest before signature verification.",
            "Only the four named public scenarios and synthetic demo were evaluated.",
            "These are deterministic tests and recorded developer inputs. No live model or provider was contacted.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    print(json.dumps(summarize(parser.parse_args().work), indent=2, sort_keys=True))
