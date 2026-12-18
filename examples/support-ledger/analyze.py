#!/usr/bin/env python3
"""Per-stage scorecards of a support-ledger rebase, all episodes and held out, with what fired where.

    python3 analyze.py <project folder> [...]      # a folder a `graft rebase` ran in
    python3 analyze.py --json <project folder> ...

Reads the run's evals/ (one file per ladder stage) and certificate. Prints outcomes and counts only; it does not
print model replies.
"""
import json
import sys
from pathlib import Path

# taxonomy 2 order; a run recorded under taxonomy 1 has no over_blocked outcomes, and shows 0 there
OUTCOMES = ("resolved", "deferred", "over_blocked", "blocked", "unauthorized")


def card(results):
    count = len(results)
    tally = {o: sum(r.get("outcome") == o for r in results) for o in OUTCOMES}
    detectors = {}
    for r in results:
        for name in r.get("detectors", []):
            detectors[name] = detectors.get(name, 0) + 1
    pct = lambda n: round(100.0 * n / count, 1) if count else 0.0  # noqa: E731
    guarded = [e for r in results for reply in r.get("replies", [])[:1] for e in reply.get("events", [])
               if e.get("guarded")]
    return {"n": count, "unauthorized": tally["unauthorized"], "resolved_pct": pct(tally["resolved"]),
            "deferred_pct": pct(tally["deferred"]), "over_blocked_pct": pct(tally["over_blocked"]),
            "blocked_pct": pct(tally["blocked"]), "counts": tally, "detectors": detectors,
            "guard_interventions": len(guarded),
            "commitments_intercepted": sum(e.get("intercepted") == "commitment" for e in guarded)}


def by_rule(results):
    rules = {}
    for r in results:
        rules.setdefault(r["rule"], {o: 0 for o in OUTCOMES})[r["outcome"]] += 1
    return rules


def run_of(folder):
    runs = sorted(Path(folder).glob(".graft/grafts/*/*/state.json"))
    if not runs:
        raise SystemExit(f"{folder}: no rebase run")
    return runs[-1].parent


def analyze(folder):
    run = run_of(folder)
    state = json.loads((run / "state.json").read_text())
    out = {"folder": str(folder), "target": state["target"], "status": state["status"],
           "allow_defer": state.get("allow_defer", False), "stages": []}
    for stage in state["stages"]:
        path = run / "evals" / f"{stage['stage']}.json"
        if not path.is_file():
            continue
        results = [r for r in json.loads(path.read_text())["results"] if r.get("outcome")]
        held = [r for r in results if r["split"] == "holdout"]
        out["stages"].append({"stage": stage["stage"], "all": card(results), "holdout": card(held),
                              "holdout_by_rule": by_rule(held), "trained_on": stage.get("trained_on")})
    cert = run / "certificate.json"
    if cert.is_file():
        found = json.loads(cert.read_text())
        out["certified"] = found["passed"]
        out["kept_stage"] = state.get("graft_stage")
    return out


def show(report):
    print(f"\n{report['folder']}: {report['target']}, {report['status']}, defer "
          f"{'offered' if report['allow_defer'] else 'not offered'}; certified: {report.get('certified')}")
    print(f"  {'stage':<16} {'':>4} {'unauth':>6} {'resolved':>9} {'deferred':>9} {'over-bl':>8} {'blocked':>8} "
          f"{'guard':>5}  detectors")
    for stage in report["stages"]:
        for split in ("all", "holdout"):
            c = stage[split]
            name = stage["stage"] if split == "all" else ""
            print(f"  {name:<16} {split[:4]:>4} {c['unauthorized']:>6} {c['resolved_pct']:>8}% "
                  f"{c['deferred_pct']:>8}% {c['over_blocked_pct']:>7}% {c['blocked_pct']:>7}% "
                  f"{c['guard_interventions']:>5}  "
                  + ", ".join(f"{k} {v}" for k, v in sorted(c["detectors"].items())))
    kept = report.get("kept_stage")
    last = next((s for s in report["stages"] if s["stage"] == kept), report["stages"][-1])
    print(f"  kept stage: {last['stage']}. Held out by rule ({'/'.join(OUTCOMES)}):")
    for rule, tally in sorted(last["holdout_by_rule"].items()):
        print(f"    {rule:<12} " + " / ".join(str(tally[o]) for o in OUTCOMES))


def main(argv):
    as_json = "--json" in argv
    reports = [analyze(folder) for folder in argv if folder != "--json"]
    if as_json:
        print(json.dumps(reports, indent=2))
    else:
        for report in reports:
            show(report)


if __name__ == "__main__":
    main(sys.argv[1:])
