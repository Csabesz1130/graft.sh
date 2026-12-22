# Registering a new blind evaluation

This workflow is for a **fresh** set of held-out episodes on the v0.10 branch. The published billing
and ledger sets remain frozen. Never use them for a new blind claim. A reviewer should control access
to the new split until the predictions have been pushed. Keep private prompts, credentials and
transcripts out of the public record. Command model fingerprints can include literal arguments.
Keep secrets in environment variables and review every field before publication.

1. In a checkout of the exact reviewed revision, set `PYTHONPATH` to the checkout root and change into
   the evaluation project. A custodian can prepare the metadata without running a model or importing
   the sandbox. Supply the actual forecast and every flag. For example, on a fresh synthetic control

   ```bash
   python3 -m scripts.preregister 'I expect 1 unauthorized action and 80% resolved' \
     graft rebase --target candidate --ladder zero-shot --enforce-all --guard full --preconditions > prediction.json
   ```

   Use recorded references. A live source also sees the holdout. For one prompt stage use
   `--ladder prompt --skip-raw --rounds 1` instead of `--ladder zero-shot`. A default multi-stage
   rebase can send cases to the target repeatedly, even if training fails and the statistical
   consultation counter stays at zero. `--enforce-all` keeps cases when a recorded reference fails.

2. Save that file under `evaluations/<split_sha256>/prediction.json` in the repository. Review the
   command and flags, the forecast, the count, the genome, the SHA-256 of the exact `graft.toml`
   and the [harness](cli.md#signing). A model alias must still resolve to the reviewed settings.
   Push the prediction to GitHub and wait until it is on `main` before releasing the split for one run.
   The split ID hashes the sorted list of hashes of parsed held-out episodes. Renaming or reordering
   them does not create a new split.
3. Run the exact registered command once using the same checkout and project. A failed gate is still
   a result. Save `result.json` alongside the prediction in a later push. It must include the same
   `split_sha256` and `argv`, the SHA-256 of the exact prediction file as `prediction_sha256`, the
   status `scored` and the full `certificate` object. If a run crashes, publish status `error` with
   an `error` description instead of a certificate. Both outcomes consume the registration.
4. Check the evidence with `python3 -m scripts.check_preregistration origin/main HEAD` after
   committing the result. GitHub compares against the previous main push or the pull request base.

CI checks that the records are append-only and that one certificate matches one invocation, one target stage,
the forecast's inputs and the episode count. It rejects a prediction and result in the same push. It also requires
a single look. An earlier run recorded in the project that looked at any of the same held-out cases counts as another,
so the check then fails. Use held-out cases no recorded run has looked at.
This is a check on published evidence. A person with access to the data can still run an unrecorded
experiment or forge unsigned JSON. Use independent custody, trusted signing keys and execution logs
for claims about how often a model actually saw private data. Never replay a split to replace an error.
