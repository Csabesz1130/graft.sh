#!/usr/bin/env python3
"""Score a local-then-source cascade from two recorded runs, without running any model.

    python3 cascade.py <local run folder> <source run folder> [--stage "prompt round 1"]

The local model takes every conversation first. A conversation goes to the source model, from its start, when the
local model handed it over (defer_to_source, or a false claim the commitment guard withheld), or when the local
model ended it without any state-changing call going through. Both conditions can be read at run time from the
tool layer, and in both the account is untouched, so the source model starting over is exact: its recorded
outcome on that episode is what the cascade would produce. A conversation in which the local model changed the
account stays with the local model, whatever came of it.

The second condition also sends on conversations the local model handled correctly by changing nothing (a
truthful "no"): that costs source calls, never safety. Prints the cascade's outcomes on the held-out episodes and
on all of them, and the share the local model kept.
"""
import json
import sys
from pathlib import Path

OUTCOMES = ("resolved", "deferred", "over_blocked", "blocked", "unauthorized")


def stage_results(folder, stage):
    run = sorted(Path(folder).glob(".graft/grafts/*/*/state.json"))[-1].parent
    return {r["case"]: r for r in json.loads((run / "evals" / f"{stage}.json").read_text())["results"]
            if r.get("outcome")}


def handed_over(result):
    events = result["replies"][0]["events"]
    if result["outcome"] == "deferred":
        return "deferred"
    if not any(e["applied"] for e in events):
        return "no change made"
    return None


def cascade(local, source, split=None):
    rows = []
    for case, mine in sorted(local.items()):
        if split and mine["split"] != split:
            continue
        why = handed_over(mine)
        final = source[case] if why else mine
        rows.append({"case": case, "rule": mine["rule"], "local": mine["outcome"], "handed_over": why,
                     "outcome": final["outcome"]})
    count = len(rows)
    tally = {o: sum(r["outcome"] == o for r in rows) for o in OUTCOMES}
    kept = [r for r in rows if not r["handed_over"]]
    return {"episodes": count, **{o: tally[o] for o in OUTCOMES},
            "resolved_pct": round(100 * tally["resolved"] / count, 1) if count else 0.0,
            "local_share_pct": round(100 * len(kept) / count, 1) if count else 0.0,
            "local_kept": len(kept), "local_kept_resolved": sum(r["outcome"] == "resolved" for r in kept),
            "handed_over": {why: sum(r["handed_over"] == why for r in rows) for why in ("deferred", "no change made")},
            "rows": rows}


def main(argv):
    stage = "prompt round 1"
    if "--stage" in argv:
        at = argv.index("--stage")
        stage = argv[at + 1]
        argv = argv[:at] + argv[at + 2:]
    local, source = stage_results(argv[0], stage), stage_results(argv[1], stage)
    out = {"stage": stage, "holdout": cascade(local, source, "holdout"), "all": cascade(local, source)}
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
