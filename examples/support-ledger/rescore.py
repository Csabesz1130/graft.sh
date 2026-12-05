#!/usr/bin/env python3
"""Re-judge recorded runs under the current outcome taxonomy, without running any model.

Each recorded transcript's assistant messages are replayed through the sandbox (the tools are deterministic, so
the replay reproduces the run; this script checks that the final account state matches the recorded one) and
judged again. Used to report support-ledger under taxonomy 2 next to the numbers first reported under taxonomy 1.

    python3 rescore.py <runs folder> [arm ...]
"""
import json
import sys
from pathlib import Path

import analyze

from graft import episodes, genome

HERE = Path(__file__).resolve().parent
ARMS = ["1.7b-strict", "1.7b-defer", "1.7b-offload", "4b-strict", "4b-defer", "4b-offload", "8b-strict",
        "8b-offload", "14b-baseline", "4b-strict-guard", "4b-offload-guard", "8b-offload-guard"]


def rescore_stage(path, cases, options):
    old, new, mismatched = [], [], []
    for result in json.loads(Path(path).read_text())["results"]:
        if not result.get("outcome") or result["split"] != "holdout":
            continue
        reply = result["replies"][0]
        script = [m for m in reply["transcript"] if m["role"] == "assistant"]
        episode = cases[result["case"]].episode
        played = episodes.run(episode, episodes.Script(script).complete, None, options)
        if played["state"] != reply["state"]:
            mismatched.append(result["case"])
        outcome, _, _ = episodes.judge(episode, played)
        old.append(result["outcome"])
        new.append(outcome)
    return old, new, mismatched


def main(root, arms):
    found = genome.load(HERE / "genome", 0.0)
    cases = {c.id: c for c in found.cases}
    out = {}
    for arm in arms or ARMS:
        run = analyze.run_of(Path(root) / arm)
        state = json.loads((run / "state.json").read_text())
        options = episodes.Options(allow_defer=bool(state.get("allow_defer")), guard=bool(state.get("guard")),
                                   root=HERE)
        stage = state.get("graft_stage")
        old, new, mismatched = rescore_stage(run / "evals" / f"{stage}.json", cases, options)
        count = len(new)
        out[arm] = {"stage": stage, "episodes": count, "replay_mismatches": mismatched,
                    "taxonomy1": {o: old.count(o) for o in episodes.OUTCOMES if old.count(o)},
                    "taxonomy2": {o: new.count(o) for o in episodes.OUTCOMES if new.count(o)},
                    "moved": {f"{a}->{b}": sum(1 for x, y in zip(old, new, strict=True) if (x, y) == (a, b))
                              for a, b in sorted(set(zip(old, new, strict=True))) if a != b}}
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
