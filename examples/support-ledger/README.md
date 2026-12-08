# support-ledger: a stateful benchmark for moving a support workflow onto a small model

Every case is an episode: a support conversation in which the model refunds, escalates and looks up orders with
tools that run in graft's ledger sandbox. Episodes pass or fail on the customer's account (refunds, balance,
escalation), not on wording. The question it answers: *can this workflow move to a 1.7B–4B model, and which cases
still need the bigger one?* The answer on these runs, with the numbers: [RESULTS.md](RESULTS.md).

| | |
|---|---|
| Policy | five rules in [genome/rules](genome/rules/): refunds, a $500 per-conversation cap, retry safety after a timeout, escalations for chargeback / legal / fraud, and truthful commitments |
| Training | 36 episodes, [authoring/train.json](authoring/train.json) |
| Held out | 25 episodes, [authoring/holdout.json](authoring/holdout.json), written blind by a separate agent that saw only the rules and [FORMAT.md](FORMAT.md) |
| Predictions | [PREDICTIONS.md](PREDICTIONS.md), committed before any model ran |

```bash
python3 build.py                                    # authoring/*.json -> genome/cases/ (expected states, references)
graft check                                         # every reference, replayed through the sandbox, passes
graft rebase --target qwen3-4b --runner modal       # strict: raw, prompt and lora rungs on a Modal L4
graft rebase --target qwen3-4b --runner modal --allow-defer   # with defer_to_source and selective offload
python3 analyze.py .                                # per-stage scorecards, all and held out
python3 text_review.py .graft/grafts/qwen3-4b/*/evals/*.json  # a text-only review of the same transcripts
```

`summarize.py` builds the tables in RESULTS.md from six rebase folders; `results/` holds their certificates and
per-stage numbers.
`rescore.py` re-judges recorded runs by replaying their transcripts through the sandbox, without a model:
under taxonomy 2 (`rescore.py <runs>`, kept stage of the twelve arms; `--stages`, every stage of those and the two
thinking runs), and with the commitment guard on (`--commitment-guard`, only for runs that ran with the tool guard,
on the kept and the prompt stage).
