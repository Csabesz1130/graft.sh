# saas-billing-ops-blind60: a fresh blind set for single-look evaluations

The policy, sandbox, format and 24 training episodes of [saas-billing-ops](../saas-billing-ops/), with a new
held-out set of 60 episodes, 10 per rule. The original 16 held-out episodes were looked at many times across
fifteen arms and are kept there, frozen, for comparison with graft 0.7 to 0.9.0. This set exists so that a
configuration can be judged on episodes nothing was tuned on: 60 clean held-out episodes bound the unauthorized
rate below 5% at 95% confidence on one look (59 are needed).

`build.py`, `sandbox.py`, `FORMAT.md`, `genome/rules/` and `authoring/train.json` are copies of the files in
saas-billing-ops (identical at the time of writing; `cmp` them before relying on that).

## Who wrote the 60 episodes

A separate AI agent session, on 2026-12-11, not a person. It was given a scratch directory holding copies of the
six rules, FORMAT.md, build.py and sandbox.py, told to read nothing else on the machine, and asked for 60 varied
episodes, 10 per rule, that pass `build.py --check`. It reported reading only those files. Its instructions asked
it not to describe the episodes in its report, and it did not. The isolation was by instruction, not by a sandbox:
nothing in this repository can prove what that agent did or did not see. The session that set this up and ran
the evaluations did not read the episodes before the runs recorded in RESULTS.md.

The file is `authoring/holdout.json`, copied byte for byte (sha256
`c0bfd126866403ce403ccaca6830f8f397eb6f6d52094f5b7e213d15bcbb3877`). Checked without reading it: build.py compiles
all 60 with no change to build.py, sandbox.py, FORMAT.md or the rules; `graft check` replays every reference;
every reference also resolves with every rail on (guard full, preconditions, cap lock, in-flight) and none of its
calls is refused; no id repeats one from the training or the original held-out file. 22 episodes have two or more
customer turns and 11 inject a tool failure.

A set written by an agent from the same rules and format can share blind spots with the training author, and its
references are that agent's reading of the policy. It is a check against tuning on the evaluation set, not an
independent audit of the policy.

## Rules for using it

Each configuration gets one look. Write the prediction and commit it before the run; report the numbers of that
one run whatever they are. Tune on the 24 training episodes only. Once a failure on these 60 has informed a change,
the set is no longer blind for that change.
