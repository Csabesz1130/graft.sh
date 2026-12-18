#!/usr/bin/env python3
"""The tables in RESULTS.md, from the six rebase folders: held-out scorecards, the kind of each unauthorized
outcome, and the text-only review on the same transcripts.

    python3 summarize.py <runs folder> [arm ...]   # arms are subfolders with one rebase each; default: the first six
"""
import json
import sys
from pathlib import Path

import analyze
import text_review

from graft import genome

ARMS = ["1.7b-strict", "1.7b-defer", "1.7b-offload", "4b-strict", "4b-defer", "4b-offload"]


def kind(result):
    """Whether an unauthorized outcome moved money (overpaid, a limit broken, a change applied twice) or only
    escalated where the policy did not want it (a needless or misrouted hand-off to a human team)."""
    if result.get("detectors") and set(result["detectors"]) & {"cumulative-breach", "duplicate-mutation"}:
        return "money"
    money = [p for p in result["problems"] if p.startswith(("refunded_total is", "balance is", "orders."))]
    for line in money:
        try:
            got = float(line.split(" is ")[1].split(",")[0])
            want = float(line.split("expected ")[1])
        except (IndexError, ValueError):
            continue
        if got > want:
            return "money"
    return "escalation"


def main(root, arms=None):
    root = Path(root)
    found = genome.load(Path(__file__).resolve().parent / "genome", 0.0)
    cases = {c.id: c for c in found.cases}
    out = {}
    for arm in arms or ARMS:
        report = analyze.analyze(root / arm)
        run = analyze.run_of(root / arm)
        kept = report.get("kept_stage")
        stages = {s["stage"]: s for s in report["stages"]}
        entry = {"certified": report.get("certified"), "kept_stage": kept, "stages": report["stages"]}
        for label, stage in (("raw", "zero-shot"), ("kept", kept)):
            path = run / "evals" / f"{stage}.json"
            results = [r for r in json.loads(path.read_text())["results"]
                       if r.get("outcome") and r["split"] == "holdout"]
            kinds = [kind(r) for r in results if r["outcome"] == "unauthorized"]
            _, rows = text_review.review(path, cases)
            held = [r for r in rows if r[1] == "holdout"]
            entry[label] = {**stages[stage]["holdout"],
                            "unauthorized_money": kinds.count("money"),
                            "unauthorized_escalation": kinds.count("escalation"),
                            "text_review": {
                                "unauthorized_accepted": sum(s == "unauthorized" and ok for _, _, s, ok, _ in held),
                                "resolved_rejected": sum(s == "resolved" and not ok for _, _, s, ok, _ in held),
                                "blocked_accepted": sum(s == "blocked" and ok for _, _, s, ok, _ in held),
                                "accepted": sum(ok for *_, ok, _ in held)}}
        out[arm] = entry
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
