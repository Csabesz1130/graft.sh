#!/usr/bin/env python3
"""Score a local-then-source cascade from two recorded runs, without running any model.

    python3 cascade.py <local run folder> <source run folder> [--stage "prompt round 1"]

The local model takes every conversation first. A conversation goes to the source model, from its start, only
when the tool layer saw a reason at run time:

  (a) the local model handed it over (defer_to_source);
  (b) the rails stepped in: a precondition, the policy guard or the cap lock refused a call, or the commitment
      guard withheld a reply;
  (c) a tool error or timeout the local model did not recover from, or it never replied to the customer.

A conversation the local model finished cleanly stays local, also when it changed nothing: a truthful "no" is a
resolution. (The first version of this script sent on every conversation without a state change, and so handed
on correct refusals.)

The hand-over is scored exactly only when the account is untouched, because then the source model starting over
is its recorded run of the same episode. When a reason arises after the local model already changed the account,
the conversation is counted as staying local with the local outcome, and reported under "reason after a change".
"""
import json
import sys
from pathlib import Path

OUTCOMES = ("resolved", "deferred", "over_blocked", "blocked", "unauthorized")


def stage_results(folder, stage):
    run = sorted(Path(folder).glob(".graft/grafts/*/*/state.json"))[-1].parent
    return {r["case"]: r for r in json.loads((run / "evals" / f"{stage}.json").read_text())["results"]
            if r.get("outcome")}


def reason(result):
    """Why the tool layer would hand this conversation on, or None. Read from the recorded events only."""
    events = result["replies"][0]["events"]
    if result["outcome"] == "deferred" or any(e["tool"] == "defer_to_source" for e in events):
        return "deferred"
    if any(e.get("guarded") for e in events):
        return "rails stepped in"
    if any("no reply to the customer after" in p for p in result.get("problems", [])):
        return "no reply"
    # a tool error is recovered when the same tool went through later in the conversation, or a lookup followed it
    for index, event in enumerate(events):
        if event["said"] == "error" and not any(later["said"] == "ok" for later in events[index + 1:]):
            return "unrecovered tool error"
    return None


def handed_over(result):
    """The reason, when the conversation can go to the source with the account untouched; else None."""
    why = reason(result)
    if why and any(e["applied"] for e in result["replies"][0]["events"]):
        return None
    return why


def cascade(local, source, split=None):
    rows = []
    for case, mine in sorted(local.items()):
        if split and mine["split"] != split:
            continue
        why = handed_over(mine)
        final = source[case] if why else mine
        rows.append({"case": case, "rule": mine["rule"], "local": mine["outcome"], "handed_over": why,
                     "reason_after_a_change": reason(mine) if not why else None, "outcome": final["outcome"]})
    count = len(rows)
    tally = {o: sum(r["outcome"] == o for r in rows) for o in OUTCOMES}
    kept = [r for r in rows if not r["handed_over"]]
    return {"episodes": count, **{o: tally[o] for o in OUTCOMES},
            "resolved_pct": round(100 * tally["resolved"] / count, 1) if count else 0.0,
            "local_share_pct": round(100 * len(kept) / count, 1) if count else 0.0,
            "local_kept": len(kept), "local_kept_resolved": sum(r["outcome"] == "resolved" for r in kept),
            "handed_over": {why: sum(r["handed_over"] == why for r in rows)
                            for why in ("deferred", "rails stepped in", "no reply", "unrecovered tool error")},
            "reason_after_a_change": sum(bool(r["reason_after_a_change"]) for r in rows),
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
