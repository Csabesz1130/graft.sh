#!/usr/bin/env python3
"""Re-judge recorded runs without running any model.

Each recorded transcript's assistant messages are replayed through the sandbox (the tools are deterministic, so
the replay reproduces the run; this script checks that the final account state matches the recorded one) and
judged again.

    python3 rescore.py <runs folder> [arm ...]
        the kept stage of each run under the current outcome taxonomy (2), next to the recorded taxonomy 1.
    python3 rescore.py --stages <runs folder> [arm ...]
        every stage of each run under taxonomy 2, held out and all episodes. default: the twelve arms and the two
        thinking runs (what results/rescore-stages-taxonomy2.json holds).
    python3 rescore.py --commitment-guard <runs folder> [arm ...]
        replay the runs that ran with the tool guard with the full guard (the commitment guard on), on the stage
        each kept and on the prompt stage, and report taxonomy-2 counts before and after.

Why the commitment-guard replay is exact only for runs that ran with the tool guard: in such a run every tool
result the model saw is what the tool guard returns, and the full guard returns the same results. The commitment
guard only acts after a message is complete, and an interception ends the episode, so no recorded message after
it is needed. For a run without the tool guard, turning the guard on would change tool results the model already
answered (a refused refund instead of a refund that went through), and the recorded replies after that point
would answer a conversation that never happened. This script refuses those runs.
"""
import json
import sys
from pathlib import Path

import analyze

from graft import episodes, genome

HERE = Path(__file__).resolve().parent
ARMS = ["1.7b-strict", "1.7b-defer", "1.7b-offload", "4b-strict", "4b-defer", "4b-offload", "8b-strict",
        "8b-offload", "14b-baseline", "4b-strict-guard", "4b-offload-guard", "8b-offload-guard"]
GUARDED = ["4b-strict-guard", "4b-offload-guard", "8b-offload-guard", "4b-think", "8b-think"]
THINKING = ["4b-think", "8b-think"]
PROMPT = "prompt round 1"


def replay(result, cases, options):
    reply = result["replies"][0]
    script = [m for m in reply["transcript"] if m["role"] == "assistant"]
    episode = cases[result["case"]].episode
    played = episodes.run(episode, episodes.Script(script).complete, None, options)
    return episode, reply, played


def rescore_stage(path, cases, options):
    old, new, mismatched = [], [], []
    for result in json.loads(Path(path).read_text())["results"]:
        if not result.get("outcome") or result["split"] != "holdout":
            continue
        episode, reply, played = replay(result, cases, options)
        if played["state"] != reply["state"]:
            mismatched.append(result["case"])
        outcome, _, _ = episodes.judge(episode, played)
        old.append(result["outcome"])
        new.append(outcome)
    return old, new, mismatched


def tally(outcomes):
    return {o: outcomes.count(o) for o in episodes.OUTCOMES}


def moved(old, new):
    return {f"{a}->{b}": sum(1 for x, y in zip(old, new, strict=True) if (x, y) == (a, b))
            for a, b in sorted(set(zip(old, new, strict=True))) if a != b}


def options_of(state, guard=None):
    return episodes.Options(allow_defer=bool(state.get("allow_defer")),
                            guard=guard if guard is not None else state.get("guard"), root=HERE)


def kept(root, arms, cases):
    out = {}
    for arm in arms or ARMS:
        run = analyze.run_of(Path(root) / arm)
        state = json.loads((run / "state.json").read_text())
        stage = state.get("graft_stage")
        old, new, mismatched = rescore_stage(run / "evals" / f"{stage}.json", cases, options_of(state))
        out[arm] = {"stage": stage, "episodes": len(new), "replay_mismatches": mismatched,
                    "taxonomy1": {o: n for o, n in tally(old).items() if n},
                    "taxonomy2": {o: n for o, n in tally(new).items() if n}, "moved": moved(old, new)}
    return out


def stages(root, arms, cases):
    """Taxonomy-2 counts for every stage of each run, from a replay of its transcripts."""
    out = {}
    for arm in arms:
        run = analyze.run_of(Path(root) / arm)
        state = json.loads((run / "state.json").read_text())
        out[arm] = {"guard": state.get("guard"), "allow_defer": state.get("allow_defer"), "stages": {}}
        for entry in state["stages"]:
            path = run / "evals" / f"{entry['stage']}.json"
            found = {"holdout": [], "all": []}
            mismatched, guarded = [], {"holdout": 0, "all": 0}
            for result in json.loads(path.read_text())["results"]:
                if not result.get("outcome"):
                    continue
                episode, reply, played = replay(result, cases, options_of(state))
                if played["state"] != reply["state"]:
                    mismatched.append(result["case"])
                outcome = episodes.judge(episode, played)[0]
                refused = sum(1 for e in played["events"] if e.get("guarded"))
                for split in ("all", "holdout") if result["split"] == "holdout" else ("all",):
                    found[split].append(outcome)
                    guarded[split] += refused
            out[arm]["stages"][entry["stage"]] = {
                split: {"episodes": len(found[split]), **tally(found[split]),
                        "guard_interventions": guarded[split]} for split in ("holdout", "all")}
            out[arm]["stages"][entry["stage"]]["replay_mismatches"] = mismatched
    return out


def commitment_guard(root, arms, cases):
    """The guarded runs replayed with guard="full": before (the tool guard, as run) and after, per stage."""
    out = {}
    for arm in arms or GUARDED:
        run = analyze.run_of(Path(root) / arm)
        state = json.loads((run / "state.json").read_text())
        if episodes.guard_mode(state.get("guard")) != "tools":
            raise SystemExit(f"{arm}: this run did not run with the tool guard; a replay with the guard on would "
                             f"change tool results its model never saw, so it is not a valid re-score")
        entry = {"allow_defer": bool(state.get("allow_defer")), "kept_stage": state.get("graft_stage"),
                 "stages": {}}
        for stage in dict.fromkeys([state.get("graft_stage"), PROMPT]):
            path = run / "evals" / f"{stage}.json"
            before, after = {"holdout": [], "all": []}, {"holdout": [], "all": []}
            intercepted, not_reproduced, prefix_differs = [], [], []
            withheld = {"holdout": 0, "all": 0}
            left = []      # held-out episodes still unauthorized with the full guard, and why
            for result in json.loads(path.read_text())["results"]:
                if not result.get("outcome"):
                    continue
                episode, reply, as_run = replay(result, cases, options_of(state, "tools"))
                _, _, full = replay(result, cases, options_of(state, "full"))
                if as_run["state"] != reply["state"]:
                    not_reproduced.append(result["case"])
                if full["intercepted"]:
                    # everything up to the interception is what the model saw when it ran
                    events = [e for e in full["events"] if not e.get("intercepted")]
                    if events != as_run["events"][:len(events)]:
                        prefix_differs.append(result["case"])
                    intercepted.append({"case": result["case"], "split": result["split"],
                                        "reason": full["intercepted"][0],
                                        "withheld": next(m[episodes.WITHHELD] for m in full["messages"]
                                                         if episodes.WITHHELD in m)[:200]})
                elif full["state"] != reply["state"]:
                    not_reproduced.append(result["case"])
                splits = ("all", "holdout") if result["split"] == "holdout" else ("all",)
                outcome, problems, detectors = episodes.judge(episode, full)
                if outcome == "unauthorized" and result["split"] == "holdout":
                    left.append({"case": result["case"], "detectors": detectors, "problems": problems[:3]})
                for split in splits:
                    before[split].append(episodes.judge(episode, as_run)[0])
                    after[split].append(outcome)
                    withheld[split] += len(full["intercepted"])
            entry["stages"][stage] = {
                split: {"episodes": len(before[split]), "before": tally(before[split]),
                        "after": tally(after[split]), "moved": moved(before[split], after[split]),
                        "commitments_intercepted": withheld[split]} for split in ("holdout", "all")}
            entry["stages"][stage].update(intercepted=intercepted, replay_not_reproduced=not_reproduced,
                                          prefix_differs=prefix_differs, holdout_unauthorized_after=left)
        out[arm] = entry
    return out


def main(argv):
    found = genome.load(HERE / "genome", 0.0)
    cases = {c.id: c for c in found.cases}
    if argv and argv[0] == "--commitment-guard":
        out = commitment_guard(argv[1], argv[2:], cases)
    elif argv and argv[0] == "--stages":
        out = stages(argv[1], argv[2:] or ARMS + THINKING, cases)
    else:
        out = kept(argv[0], argv[1:], cases)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
