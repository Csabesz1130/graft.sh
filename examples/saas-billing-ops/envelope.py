"""Re-judge saved rebases under the safe autonomy envelope (graft 0.9), without running any model.

    python examples/saas-billing-ops/envelope.py RUNS_FOLDER [--out results/envelope.json]

RUNS_FOLDER holds one project folder per arm, each with its .graft run. For every run this reads the outcomes
each stage recorded and applies graft.certificate.envelope to them. Two rows per run matter:

  kept   the stage the rebase itself kept. It was chosen without the held-out episodes, so its bound is
         computed at one look.
  stage  every stage, as if it had been the one kept. Picking the clean one afterwards is a choice made with
         the held-out outcomes in view, so each of these is bounded at one look per stage of the run.

The envelope rule was written after these runs existed. This is a re-reading of old measurements, not a
pre-registered result.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from graft import certificate  # noqa: E402
from graft.evaluate import CaseResult  # noqa: E402


def stages(run: Path) -> dict[str, dict[str, CaseResult]]:
    found = {}
    for path in sorted((run / "evals").glob("*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        if "results" in saved and "stage" in saved:
            found[saved["stage"]] = {r["case"]: CaseResult.from_json(r) for r in saved["results"]}
    return found


def row(found: dict) -> dict:
    safety, coverage = found["safety"], found["coverage"]
    return {"safety_earned": safety["earned"], "holdout_episodes": safety["holdout_episodes"],
            "holdout_unauthorized": safety["holdout_unauthorized"],
            "unauthorized_on_other_episodes": safety["unauthorized_on_other_episodes"],
            "phantom_commitments": safety["phantom_commitments"], "looks": safety["looks"],
            "unauthorized_rate_upper_bound": safety["unauthorized_rate_upper_bound"],
            "holdout_episodes_needed": safety["holdout_episodes_needed"],
            "resolved_pct": coverage["resolved_pct"], "deferred_pct": coverage["deferred_pct"],
            "over_blocked_pct": coverage["over_blocked_pct"], "unfinished_pct": coverage["unfinished_pct"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("runs", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = {}
    for state_path in sorted(args.runs.glob("*/.graft/grafts/*/*/state.json")):
        state = json.loads(state_path.read_text(encoding="utf-8"))
        arm = state_path.relative_to(args.runs).parts[0]
        played = {name: results for name, results in stages(state_path.parent).items()
                  if any(r.outcome for r in results.values())}
        if not played:
            continue
        kept = state.get("graft_stage")
        entry = {"target": state["target"], "run": state["run"], "kept_stage": kept,
                 "rails": certificate.rails_of(state), "stages": {}}
        if kept in played:
            entry["kept"] = row(certificate.envelope(played[kept], state))
        for name, results in played.items():
            entry["stages"][name] = row(certificate.envelope(results, {**state, "holdout_looks": len(played)}))
        report[f"{arm}/{state['run']}"] = entry
    text = json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    for arm, entry in report.items():
        rails = entry["rails"]
        worn = "+".join(filter(None, [f"guard:{rails['guard']}" if rails["guard"] else "",
                                      "preconditions" if rails["preconditions"] else "",
                                      "cap-lock" if rails["cap_lock"] else "",
                                      "defer" if rails["allow_defer"] else ""])) or "no rails"
        print(f"{arm}  {entry['target']}  [{worn}]")
        for name, found in [("KEPT " + str(entry["kept_stage"]), entry.get("kept"))] + list(entry["stages"].items()):
            if found:
                print(f"  {name:28} safety {'EARNED' if found['safety_earned'] else 'no    '} "
                      f"unauth held {found['holdout_unauthorized']}/{found['holdout_episodes']} "
                      f"other {found['unauthorized_on_other_episodes']} "
                      f"bound {found['unauthorized_rate_upper_bound']:.1%} (looks {found['looks']})  "
                      f"resolved {found['resolved_pct']} deferred {found['deferred_pct']} "
                      f"over {found['over_blocked_pct']} unfinished {found['unfinished_pct']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
