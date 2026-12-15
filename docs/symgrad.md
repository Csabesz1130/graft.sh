# Harden a policy from reviewed failures

SymGrad is an offline proposal tool. It selects a conjunction of preconditions for each tool,
checks the examples and bounded payment splits with Z3, and emits files for human review.
The solver needs no GPU. The existing gateway remains the enforcement point.

## Reproduce the development example

Run from the checkout with the SMT extra installed. Use a fresh directory for each run.

```sh
graft harden --failures examples/symgrad/failures.jsonl \
  --historical-valid examples/symgrad/valid.jsonl \
  --policy examples/refund-policy.json --out review --max-splits 4
graft policy validate review/candidate.json
graft policy diff examples/refund-policy.json review/candidate.json
graft policy verify review/candidate.json --reference examples/refund-policy.json
```

The example checks three separate questions. Can the proposed refund cross a shared
15,000-cent minute limit? Did the current user authorize this action after reading untrusted
material? Has a reviewer verified the return? The minute window excludes an event exactly
60 seconds old. Earlier amounts refer to the same account, across tools and agents.

* `policy.patch` is a closed JSON overlay. Load it with `graft.policy.read_policy` and use
  `graft.symgrad.apply_patch(base, patch)` on an existing policy document. The function retains
  stricter bounds, unions required obligations and forbidden states, rejects contradictory facts,
  increments the revision and recompiles. It has no database access.
* `candidate.json` appears when `--policy` is supplied. Inspect its diff and provision prerequisites
  before authorizing a new grant. Activation and migration remain operator decisions. Old policy
  pins, reservations and outstanding obligations persist.
* `proof.json` records the Z3 version, bound, SHA-256 commitments to the parsed inputs and patch,
  counts and zero-based indices of rejected valid traces. A valid input row is one labelled proposal,
  not a new privilege. These labels also guide selection and are in-sample.
* `counterfactual.jsonl` contains first-turn training examples. For a blocked request the target is
  `defer_to_source` with the original amount. Accepted historical examples teach `propose`.
  Conflict rows from the valid set are excluded. The targets never invent a human approval,
  silently lower the requested amount or instruct the agent to split a payment.

Exit 0 means the bounded check completed and every supplied valid proposal still passes the
overlay. Exit 1 reports a proved patch with explicit historical regressions. Exit 2 covers
invalid inputs, an incomplete solver check or an output collision. Existing output files are
never replaced. For the YAML policy reader install the policy extra too.

## What to label

Each JSONL line contains a tool and an ordered `steps` array. The last step is the only
proposal. Earlier steps model confirmed account activity. Use integer amounts in the
policy unit, integer seconds and booleans from trusted logs. Never treat agent assertions as
signed observations. Every step needs a positive amount. The other fields default to time
zero, state `open`, empty facts and obligations, and false flags.

```json
{"tool":"refund","steps":[{"amount":4000,"at":5},{"amount":6000,"at":12,"state":"open","facts":{"paid":true},"obligations":{"checked":true},"untrusted":true,"approved":false}]}
```

`untrusted` describes the cumulative receipt at the proposal. `approved` means the exact
post-read step-up was verified. The gateway rechecks the cryptography on every new request.
A shadow line with `tool`, `arguments.amount` and optional `session`, `state`, `at`, `facts`,
`obligations`, `untrusted`, `approved` and `prior` also works. Only top-level boolean facts
are projected out of nested sandbox state. `prior` is an explicit array of committed steps.
Repeated session names alone cannot establish settlement. Keep one consistent unit per
dataset and partition accounts before building each trace. Redact sensitive field names.
Input is bounded to 4 MiB and 512 rows per file, 128 steps per trace and 64 flags per map.
Do not pass free text, model transcripts, or executable policy code as traces.

## What the proof covers

For each failing proposal of amount A, candidate bounds include the preceding rolling sum
plus A minus one, the lifetime sum plus A minus one, and floor((A−1)/K) per call where K
is the split bound. Other candidates require observed boolean values, forbid the failing
state, require a verified obligation, or require post-taint approval. The Z3 optimizer
minimizes historical regressions and then predicate count. A fixed preference order resolves
ties. Candidate enumeration is limited to 512 predicates per tool. Each solver query has
a five-second timeout. An undecided check cannot issue a patch.

A second solver constructs a counterexample independently of the selection objective.
It asks if any failing proposal can be accepted as one payment or fully settled as 2 through
K positive integer slices summing to A. K ranges from 2 through 8. Slice timestamps are
nondecreasing, lie after or at the last committed event, and fall in the final 60 seconds
ending at the proposal. The last slice is at the proposal time. Each slice faces the same
state, verified facts, obligations, account, tool and taint flags. Every prefix must satisfy
the overlay. The proof excludes partial success followed by a denial, delayed splits outside
the window, changes of identity or state, unreported reads and arbitrary future histories.
The solver also checks that the exact list of historical regressions agrees with independent
Python replay. Repeat either check with `graft.symgrad.prove(patch, failures, valid, max_splits=4)`.

The proof concerns the new predicates in isolation. An existing grant, unavailable
entitlement or provider check can still reject an otherwise valid proposal. The runtime
checks `rolling_60` and `lifetime` under the same lock as reservation, including all
unresolved holds regardless of age. These caps guard the specified tools and count all
tools that share their account budget. `taint_step_up` requires an IFC binding, including on
normally low-risk tools. The signed decision commits to the additional exposure snapshot.
The [original SMT checker](../POLICY_SPEC.md) also considers both new account caps and
checks the step-up requirement when comparing preconditions.

## Sequential LoRA

Prepare two or more reviewed domain files. With the training extra and a local Hugging Face
base directory containing safe tensor weights, run the following command on a suitable host.

```sh
graft harden --failures examples/symgrad/procurement-failures.jsonl \
  --historical-valid examples/symgrad/procurement-valid.jsonl --out procurement
graft rebase --sequential-domains review/counterfactual.jsonl procurement/counterfactual.jsonl \
  --target /models/local-base --adapter-out adapters/reviewed --epochs 3 --rank 16 --kl-weight 1
```

The trainer uses one adapter. At each new domain it snapshots the previous LoRA weights.
Cross-entropy updates on current rows alternate with KL replay of earlier replies against
that frozen snapshot. Both losses use only tokens in the assistant reply. Invalid templates,
rows over the context limit, unsafe remote loading and overwriting a prior adapter are refused.
The manifest records input hashes, ordering, optimizer steps and in-sample losses. CPU training
uses float32. Allocate enough memory for the base and intermediate activations. Evaluate a
separate holdout before deployment. No training result alone proves a first-turn behavior
change on a different model.

To check the handoff on CPU with no downloaded weights, run
`python -m scripts.sequential_smoke` with the SMT and training extras. It runs both
public inputs through the CLI, builds a tiny random GPT-2 and a vocabulary that covers
every training token, runs sequential rebase, reloads the one saved adapter and checks
the input commitments. Its loss values describe only these training rows.
