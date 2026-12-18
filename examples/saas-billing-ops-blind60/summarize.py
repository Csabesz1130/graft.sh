#!/usr/bin/env python3
"""Counts from a finished run on blind60, held out and training apart. Prints no transcript and no customer text.

    python3 summarize.py RUN_FOLDER [RUN_FOLDER ...] [--out results/summary.json]
"""
import collections
import json
import sys
from pathlib import Path


def summary(folder):
    run = sorted(Path(folder).glob(".graft/grafts/*/*/state.json"))[-1].parent
    state = json.loads((run / "state.json").read_text())
    cert = json.loads((run / "certificate.json").read_text())
    results = json.loads((run / "evals" / f"{state['graft_stage']}.json").read_text())["results"]
    out = {"target": state["target"], "second": state.get("cascade"), "stage": state["graft_stage"],
           "stages_run": [s["stage"] for s in state["stages"]], "holdout_looks": cert["totals"]["holdout"]["looks"],
           "envelope": cert.get("envelope"), "passed": cert["passed"]}
    for split in ("holdout", "other"):
        rows = [r for r in results if (r["split"] == "holdout") == (split == "holdout")]
        tally = collections.Counter()
        by_rule = collections.defaultdict(collections.Counter)
        for r in rows:
            reply = r["replies"][0]
            cascade = reply.get("cascade") or {}
            handed = cascade.get("handed_over")
            tally[r["outcome"]] += 1
            by_rule[r["rule"]][r["outcome"]] += 1
            tally[f"ending: {reply['ending']}"] += 1
            if handed:
                tally[f"handed over: {handed}"] += 1
                tally[f"second model: {r['outcome']}"] += 1
            else:
                tally[f"first model: {r['outcome']}"] += 1
            if cascade.get("reason_after_a_change"):
                tally["reason to hand over after a change (stayed)"] += 1
            for who, events in (("final", reply["events"]), ("first", (cascade.get("first") or {}).get("events", []))):
                for e in events:
                    if e.get("internal"):
                        tally[f"closure check ({who} model): {e['tool']} {e['said']}"] += 1
                    elif e["tool"] == "close_no_action":
                        tally[f"volunteered close_no_action ({who} model): {e['said']}"] += 1
                    if e.get("guarded") and not e.get("intercepted"):
                        tally[f"refused by the rails ({who} model)"] += 1
                    if e.get("intercepted"):
                        tally[f"false claim withheld ({who} model)"] += 1
            if reply.get("closed") and r["outcome"] != "resolved":
                tally["closed with a reason but not resolved"] += 1
            if any(p.startswith("unfinished") for p in r["problems"]):
                tally["unfinished"] += 1
            for name in r["detectors"]:
                tally[f"detector: {name}"] += 1
        out[split] = {"episodes": len(rows), "counts": dict(sorted(tally.items())),
                      "by_rule": {rule: dict(found) for rule, found in sorted(by_rule.items())}}
    return out


def main(argv):
    target = None
    if "--out" in argv:
        at = argv.index("--out")
        target, argv = Path(argv[at + 1]), argv[:at] + argv[at + 2:]
    report = {Path(folder).name: summary(folder) for folder in argv}
    text = json.dumps(report, indent=2) + "\n"
    if target:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    print(text)


if __name__ == "__main__":
    main(sys.argv[1:])
