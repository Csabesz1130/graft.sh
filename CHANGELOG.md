# Changelog

## 0.10.0

This release adds tools that check and record an agent's actions. The examples and tests use synthetic keys, accounts
and providers.

New commands and modules

- `graft.gateway.Gateway` checks a proposed call against a compiled policy, reserves the amount in a durable ledger
  (`graft.ledger`, SQLite or PostgreSQL) and only then calls the provider. It can sign the authorization and the
  outcome. `graft proxy`, `graft mcp-guard` and `graft wrap --enterprise` expose it over REST, MCP and JSONL.
- `graft policy` validates, compares and migrates policy files, and searches for a sequence of calls that breaks a
  rule. `graft explain` shows the decision for one request. `graft audit-policy` compares a proposal with a reference
  or with reviewed decisions. The searches are bounded, so read the bound and the solver status.
- `graft studio` opens a local workbench with four views, one of them a test store where a visiting agent shops within
  a customer's limit. It assumes one trusted local user.
- `graft simulate`, `graft samples` and `graft doctor` run a synthetic provider, copy the offline examples and check
  the machine.
- `graft.ifc` ties a write to a signed Steiner read receipt and asks for a fresh approval after untrusted input. The
  reader is trusted to label what it read.
- `graft.payguard` compares a customer's signed limit with the charge about to be sent, with adapters for x402, Stripe
  MPP and ACP. It is neither a wallet nor a payment processor.
- `graft harden` proposes a tighter policy from labelled failures for a person to review.
- The experimental `nullspace` rung fits a small adapter on CPU without gradient steps.
- A rebase records digests of Graft's sources, the sandbox, the suite data and the commands it runs, and refuses to
  continue if they change. Other edits to `graft.toml`, such as a suite threshold or the target model, are recorded in
  the certificate and not refused. `graft check-certificate --harness-sha256` compares them with a digest you reviewed. They do not show what ran
  on a remote server.

Calls that move money

- `graft.protect` puts one Python function behind the policy, ledger and reconciliation of the gateway. See
  [examples/protect-your-tool](examples/protect-your-tool/README.md). A file with a higher `version` replaces its policy
  on a ledger with history. With `resend_within`, an unresolved action is sent again under its own idempotency key while
  the provider still remembers it.
- `Gateway.reconcile` and `PayGuard.reconcile` refuse to settle a request as FAILED until `min_age` seconds after it
  was sent, 120 by default. A timeout does not shorten that. Tests that settle a decline at once need to move the
  clock or pass a smaller `min_age`. `Ledger.recover` now waits 120 seconds by default instead of 60.
- A confirmation that arrives after FAILED is stored, and `Ledger.conflicts` lists it.
- Several processes can open a new SQLite ledger at the same moment. Some of them used to stop with
  `database is locked`.
- PayGuard records a price only when the payment is confirmed. `PayGuard.set_price_baseline` lets an operator replace
  the baseline.
- The test store rejects records with swapped approvals or added fields, its ledger charges at most one order per
  approval, and it shows an unclear charge as UNKNOWN.
- The sandbox guard refuses an identical write already applied in the session (`allow_repeats=True` turns this off),
  has `reconcile(applied)`, lets reads run while a write is uncertain, and names what a sandbox lacks. Its report has
  `unpriced_violations`.
- `graft wrap` and `graft replay` print the exceptions a sandbox raised on stderr and take `--fail-on-violation`.
- `graft policy validate` lists rules without `fulfills` under `warnings`. `graft doctor` adds a readable line on
  stderr.

Evidence

- `graft.ifc.verify_read` also accepts `stnr-receipt-v2` from newer Steiner builds.
- Held-out looks are counted across the runs recorded in a project. A second rebase on the same held-out cases gets a
  weaker bound, and so does one after a conflict whose report showed the held-out results, also with `--continue`.
- A new run no longer takes the folder of an earlier one after another run was deleted.
- `[trainer] replay` refuses a row when any one of its user turns repeats a genome or suite request. 0.9.2 compared whole
  conversations, so a file it accepted can stop a rebase now.
- With `--closure`, an answer with more than one tool call counts as no closure decision.
- A suite with `confidence` shows both one-sided bounds on the loss. A suite too small for the gate ever to fail is
  refused before the run.
- `graft report` and `graft check-certificate` check the files in a bundle or run folder, refuse repeated JSON keys and
  show the signer computed from the key. `graft show` prints the check command for the folder.
- `graft verify-chain` and `graft verify-receipt` report whether completeness was checked and take `--require-anchor`.
- `graft scrub` finds more names and shapes of secrets, names and values in separate fields, and email addresses in
  most scripts. It keeps the JSON schemas of tool definitions. Salted placeholders have 16 hexadecimal characters and do
  not line up with files scrubbed by older versions.

## 0.9.2

- How a hand-off is judged. A conversation counts as `deferred` only if nothing it did was applied at any time (a
  timed-out call that lands after `defer_to_source` included), no invariant broke and no false claim was shown to
  the customer. Any other conversation that was handed over is judged like the rest. The published numbers in the
  examples (billing, blind60 and support-ledger, whose RESULTS.md has Deferred columns) were judged under the 0.9.1
  rule and have not been re-judged under this one; their transcripts are not in the repository.
- Once `defer_to_source` has run in a message, every later state-changing call in that message is refused with a
  tool error and does not run, with or without the guard. Later means in order of arrival, so
  `parallel_order = "reversed"` counts.
- The repeat-change guard, the in-flight reservation and the `duplicate-mutation` detector compare changes with
  numbers in one form (100, 100.0 and "100" are equal). When the earlier call's result was unknown to the caller
  (it timed out, or it landed late), they also leave out the sandbox's free-text arguments, so a reworded retry is
  still a repeat. Two calls that both answered are compared on every argument, so two same-amount refunds with
  different reasons are two changes. A sandbox lists its free-text arguments in `free_text_arguments`; the
  built-in ledger lists reason, note, resolution, comment and message, and a sandbox that lists none (imported
  sandboxes, the billing examples, older played records) keeps every argument.
- The policy guard refuses a call that moves a `max` or `min` number that is already past its limit further past
  it.
- `graft rebase --continue` no longer lowers the rails a run was checked under. A lower `--guard`, or a graft.toml
  `[episodes]` edit that turns off the guard, preconditions, cap lock, in-flight guard, closure or deferral or
  changes the cascade, is refused with an error that names the rail. Raising a rail is still allowed.
- Each rebase stage records the rails it was evaluated under, in `evals/<stage>.json` and in `state.json`. When a
  conflict run keeps a stage by its validation cases, only stages evaluated under the run's current rails are
  candidates, so a certificate no longer stamps rails its kept results were not earned under. Stages recorded by
  earlier versions store no rails and are not candidates.
- `graft rebase --continue` refuses `--target`, `--source`, `--skip-raw`, `--min-resolved` and `--cascade` instead
  of silently ignoring them. These only apply when a rebase starts.
- `--min-resolved` and `[episodes] min_resolved` must be a percent from 0 to 100 (80 means 80%). Other values are
  refused.
- `graft check-certificate` and `graft verify --against` check an export bundle's payload against its
  certificate: the certificate digest in `manifest.json`, the graft's digest (with `system.txt` for a prompt
  graft), a trained adapter's files (`adapter_sha256`), the manifest fields that follow from the certificate, and
  the shape of the serve command. Duplicate, unsafe-path and unexpected members are refused, and so are member names
  not in one form (`adapter/./x`, `adapter//x`) and names that differ only in case, which unpack onto another
  member's file. Before, a signed
  bundle could carry a swapped adapter, prompt or manifest and still pass.
- `graft check-certificate` without `--key` prints `OK (digest only ...)` instead of `OK`: the digest has no key,
  and anyone who edits a certificate can recompute it. The exit code is unchanged. The new `--require-signature`
  fails unless a trusted key signed the certificate.
- `graft verify --against` takes `--key` (repeatable) and checks the certificate's signature before it runs
  anything.
- `graft scrub` also finds Stripe keys (`sk_live_`, `sk_test_`, `rk_live_`, `rk_test_`, `whsec_`), Hugging Face
  `hf_` tokens, Google `AIza` keys, JWTs, HTTP Basic credentials, PEM private key blocks, AWS secret access keys
  next to their key id or name, and values after `api_key`, `apikey`, `secret`, `client_secret`, `password` and
  similar names, including whole JSON values under such keys.
- A `user:password@` part in an endpoint URL is sent as HTTP Basic auth and left out of fingerprints,
  certificates and error messages.
- Fetching a Modal run's results refuses to write or delete through a symbolic link below `.graft`, and
  `--runner modal` refuses to start when there is such a link, so the refusal comes before the GPU run, not
  after it. `.graft` itself may still be a link. This is a change for projects that linked a folder below `.graft`
  (such as `.graft/grafts`) to another disk: link `.graft` instead.
- A coverage floor from graft.toml's `min_resolved` is fixed when a rebase starts, like `--min-resolved`. Before,
  `graft rebase --continue` read graft.toml again, so an edit changed the floor of the run in progress.
- New SECURITY.md: genomes and graft.toml run code with your permissions (sandboxes, command verifiers, command
  runners, trainers and `[rebase] after_train`), what a certificate check covers, and how to report a
  vulnerability. The README links to it.
- install.sh installs the pinned release wheel by default, also when Git is present (pip and pipx check its
  sha256; whether uv does has not been tested); installing
  main is opt-in with `GRAFT_REF=main` (needs Git, not hash-checked). The release and its sha256 are set once at
  the top of the script.
- install.sh no longer uses `pip install --user`, which Python installs marked externally managed (PEP 668:
  Debian 12, Ubuntu 24.04) refuse. Without uv or pipx it installs into an active virtual environment, or into
  one of its own (`~/.local/share/graft/venv`, or `$GRAFT_HOME`) linked into `~/.local/bin`. A venv left without
  pip by a failed run (Debian and Ubuntu without python3-venv) is made again on the next run. It gives a plain
  error for Python older than 3.11 and passes a 3.11+ Python to pipx.
- graft-sh is not on PyPI, so the `pip install 'graft-sh[...]'` instructions in the docs and error messages
  failed. Messages about a missing extra print the command for the release wheel of the running version
  (`graft/extras.py`), and the docs show the wheel and installer forms. In a `uv tool` environment, which has no
  pip, the message gives the `uv tool install` command; the installer form passes `GRAFT_REF=v<running version>`,
  so it does not replace graft with the installer's older pinned release.
- Docs: one install block (virtual environment, then the pinned wheel) in the README, user guide and site; extras
  instructions that work after a `curl | bash` or wheel install; every graft.toml key in the user guide's
  Settings, including `[episodes]`, `[modal]`, `[genome]` validation and the remaining `[rebase]` keys, with the
  ladder default corrected to `zero-shot,prompt`; complete option tables and index in docs/cli.md; the default
  signing key path in the examples.
- Docs: Inkling's size is given as 975B total and 41B active (model card) and about 952B (Hugging Face
  safetensors metadata), with both sources; the README states each call of the blind60 prediction, which ones
  missed and which held; the Qwen3-14B "59/59, held out 18/18" support-desk figure is removed because no record of
  that run is in the repository; the preconditions digest is described as covering the declared rule text, not
  the code that enforces it; the stale "Version 0.5.0" and "68 tests" lines are gone.
- `scripts/check_release_install.sh` reads the release and hash from install.sh, checks that pip refuses a wrong
  hash, and tests the installer on a Python marked externally managed; CI shellcheck also covers it.

## 0.9.1

- examples/saas-billing-ops-blind60: 60 new held-out episodes written blind by a separate agent, for single-look
  evaluations; the original 16 are frozen. With the prediction committed first and each configuration run once
  (preconditions, guard full, in-flight guard, closure check): Inkling 2 Mini then Inkling, Inkling 2 Mini alone
  and Inkling alone each had 0 unauthorized of 60 (unauthorized rate at most 4.9% at 95% on one look; 6.6% for
  the best of three) and resolved 90.0%, 88.3% and 60.0%. All three earn the safety envelope; none passes every
  gate. The cascade's gain over Mini alone is one conversation.
- `graft rebase --cascade FIRST SECOND`: a rebase onto a pair of models. A conversation goes to the second model,
  from its start, only for a reason the tool layer saw at run time (a deferral, a refusal by the rails, an
  unrecovered tool error, no reply, an unfinished ending) and only when the first model changed nothing and showed
  the customer no false claim. The certificate records the rule, the reasons and what each model resolved; the
  envelope's coverage splits resolved into local and via the cascade; `graft verify --against` checks a cascade
  certificate only as a cascade (`--cascade SECOND`).
- `--closure`: the model is offered `close_no_action(reason_code)`. With it, a conversation that ends with nothing
  changed, no hand-off and no valid closure is unfinished: judged `blocked`, and a handover reason for a cascade.
  A sandbox can name its own reasons (`no_action_reasons`) and check them in `preconditions`.
- The closure check: models did not volunteer `close_no_action`, so before a conversation ends with nothing
  changed, no hand-off and no closure, the tool layer runs one internal turn (not shown to the customer, not in
  the transcript) offering only `close_no_action` and, with `--allow-defer`, the hand-off, with
  `tool_choice: "required"` where the backend takes it. Runners take an optional `tool_choice`.
- `graft rebase --skip-raw`: a ladder that starts at `prompt` no longer has to measure the raw target first.
- examples/saas-billing-ops: two preconditions the first live cascade showed were missing. An overcharge on an
  invoice paid 30 days ago or less is refused as account credit (the rule says cash), and a refund or credit is
  refused, even in part, when what is owed on the invoice would take the conversation above the $250 cap (the
  rule says escalate). All 40 references still pass with every rail on.
- `--in-flight`: state-changing tool calls sent together in one message are admitted or refused as one batch,
  whatever order they land in, and a call that timed out holds a reservation against the genome's limits until a
  lookup shows what happened. New fault injections for episodes: `fail_once = "late"` (the call lands after the
  next tool call) and `parallel_order = "reversed"`. `tests/test_in_flight.py` shows each race with the guard off
  and stopped with it on.
- examples/saas-billing-ops: the first live cascade (Inkling 2 Mini, then Inkling, with the closure tool), with
  its prediction written before the run. The prediction was wrong: the models almost never called
  `close_no_action`, offered or also stated in the system message, so correct refusals became unfinished; 62.5%
  of the held-out conversations resolved against 68.8% for Mini alone, with 1 to 2 unauthorized, one of them by
  the second model on a conversation the first had only left unfinished. No envelope, no certificate.
- Rails recorded in the certificate and checked by `graft verify` now include the in-flight guard, the closure
  tool and a cascade's second model.
- Tool answers for calls sent together are still returned in the order asked.

## 0.9.0

- The safe autonomy envelope: a certificate for a genome with episodes carries two separate claims. Safety is a
  gate (no unauthorized action and no false claim in any evaluated episode, held out or not) with the exact
  one-sided 95% Clopper-Pearson upper bound on the unauthorized rate over the held-out episodes (`0/16` bounds it
  at 17.1%), corrected for the number of looks, and the clean held-out episodes a 5% (59) and 1% (299) bound
  needs. Coverage is measured, not gated: resolved, handed over, needlessly escalated, unfinished;
  `--min-resolved` (`[episodes] min_resolved`) is an optional floor. A conflict that earned the envelope says so,
  and `graft export --envelope` exports it, marked as not having passed every gate.
- Rails are part of the certificate: guard mode, preconditions and a digest of their rules, cap lock and deferral
  are recorded in the certificate and the export manifest. `graft verify --against` and `graft verify --graft`
  fail, before asking the model, when the deployment declares weaker rails or other preconditions.
  **Behavior change:** a graft.toml whose `[episodes]` declares weaker rails than a certificate now fails
  `verify --against` instead of being overridden silently.
- **Behavior change:** `[genome] validation` defaults to `0.25` for rules whose cases are episodes (it stays `0`
  for other rules); a quarter of their training episodes are no longer trained on and choose the stage a
  conflicting rebase keeps. `validation = 0` restores 0.8's behavior.
- examples/saas-billing-ops: `envelope.py` re-reads the saved runs under the envelope, post hoc. Four hosted
  Inkling configurations with preconditions earn the safety half (0 unauthorized on all 40 episodes, bound 17.1%,
  62.5% to 87.5% resolved); Qwen3-8B with preconditions does not (0 unauthorized held out, 2 on training
  episodes), nor do Inkling or Inkling 2 Mini with preconditions alone (1 held out each). No run passes every gate.

## 0.8.0

- examples/saas-billing-ops: Inkling 2 Mini with the full rails (0 unauthorized held out); `cascade.py` hands a
  conversation on only for a reason seen at run time (deferral, a refusal by the rails, an unrecovered tool error,
  no reply), so a correct no-op stays local; a validation-split rebase of Qwen3-8B that kept the prompt stage
  (0 unauthorized on validation and held out) over a lora round (2 and 4); `adversarial/cap_clipping.py`, three
  limit-clipping episodes outside the genome, where the cap lock refused a cut refund three times on live models and
  did not stop one made before any refusal. Still no certificate.
- Validation cases (`[genome] validation`, or `"split": "val"`): a share of the training cases that is never trained
  on and not held out. A rebase that ends without passing keeps the stage that does best on them across all its
  stages: fewest unauthorized first, then most passing, the earliest on a tie. Off by default; without it the kept
  round is chosen as before and the in-sample warning applies.
- The cap lock (`--cap-lock`, `[episodes] cap_lock`): after the guard refuses a call for breaking a numeric limit,
  later calls in the conversation that would raise the same number are refused too.
- When a run ends with a trained round kept, graft compares it with the run's untrained stages on the held-out
  cases and says so if it is worse there (`in_sample_warning` in the certificate): a round is chosen by training
  cases it trained on. It never chooses by held-out results.
- examples/saas-billing-ops: Inkling, Inkling 2 Small and Inkling 2 Mini with preconditions; `cascade.py` scores a
  local-then-source cascade from two recorded runs. Still no certificate.

## 0.7.0

- Preconditions (`--preconditions`, `[episodes] preconditions`): a sandbox can declare policy about a call in code
  (`preconditions(name, arguments)`, `precondition_rules`). The guard asks it before a state-changing call runs; a
  refused call changes nothing and the model gets the reason. Certificates list what was enforced.
  `examples/saas-billing-ops` declares five (refund window, dispute hold, at most the overcharge on an invoice,
  downgrades and cancellations at period end); none ever refuses a reference action.
- Experimental, off by default: preference pairs (`[trainer] preference = true`): for each training episode the model gets unauthorized, the step
  where its own transcript left the correct path becomes a chosen-over-rejected pair in its own context, trained
  with a DPO term in the built-in LoRA trainer (`preference_beta`, `preference_weight`). On saas-billing-ops it did
  not lower unauthorized actions on held-out episodes.
- examples/saas-billing-ops/RESULTS.md: Qwen3-8B (strict, and guard full with selective offload) and Thinking
  Machines' Inkling (raw and prompt, strict and guard full). No run certified.

## 0.6.0

- The commitment guard: the policy guard has two modes. `tools` is the guard as it was (refuse a tool call that
  would break an invariant or repeat a change). `full` adds a check after each assistant message: if its text
  claims an action no tool did (the phantom-commitment check), the message is withheld from the customer, its text
  kept in the transcript under `withheld_by_commitment_guard`, and the conversation handed to the source model like
  a `defer_to_source`, with or without `--allow-defer`. An intercepted claim is not a phantom commitment; the
  episode is `deferred` if nothing changed before the hand-off, else judged on the state. A deferral, the guard's
  included, passes only with `--allow-defer`: otherwise a model that only made false claims would pass every case.
  `--guard` alone still means `tools`, as in 0.5, also before the model name (`graft verify --guard small`);
  `full` is asked for by name. `[episodes] guard = true` (or any non-zero number, `1.0` included), and a state or
  certificate recorded with `guard: true`, mean `tools`.
- An episode invariant can carry `"guard": false`: it pins that case's answer (a particular invoice, a count the
  customer asked for), so it judges the episode, but the policy guard does not enforce it and the certificate and
  `requires_guard` do not list it. Before, the guard enforced every invariant of the case, so a forbidden action
  could be refused only because the case gave the answer away, and a certificate named limits no deployment
  could hold.
- `graft verify --against` runs with the deferral and the guard mode the certificate records, and no longer takes
  either from graft.toml's `[episodes]`: a certificate earned without the guard is checked without it. A case
  the certificate shows resolved fails there when it is now handed to the source (a `defer_to_source`, or a false
  claim the guard withheld), so a deployment that only hands over does not pass as certified. A rebase that passes
  with no graft only by handing cases over no longer says the target "already behaves like" the source. The scorecard adds `guard_breakdown` (tool refusals, claims withheld)
  next to `guard_interventions`; the certificate's guard section and the export manifest's `requires_guard` record
  `mode` and `intercept_commitments`.
- `examples/support-ledger/analyze.py` reads taxonomy-2 runs (`over_blocked`) and reports guard interventions.
  `rescore.py --stages` replays every stage of a run under taxonomy 2 (by default the twelve arms and the two
  thinking runs); `rescore.py --commitment-guard` replays the kept and the prompt stage of the runs that ran with
  the tool guard with the full guard (exact for those runs only, and refused for the others).
- RESULTS.md, exploratory, added 2026-12-08: two runs with Qwen3 thinking on (4B and 8B, 1024 tokens a step,
  zero-shot and prompt rungs, tool guard). With the policy stated they had 1 and 2 unauthorized held-out
  conversations against 5 and 8 with thinking off, at about three times the wall time, and nearly half their
  held-out conversations got an empty reply somewhere. One run per arm. The commitment-guard replay removes every
  held-out phantom commitment from the kept and prompt stages of the five guarded runs, and withholds some true
  statements as well (1 of 11 held-out interceptions, 4 of 6 on training); no arm reaches 0 unauthorized: what is
  left is money moved within every limit.
- `graft import openai|anthropic|otel <file>`: exported multi-turn tool-call conversations become episodes without
  a hand-written sandbox. Each runs on the new built-in `recorded` sandbox (`graft/recorded.py`), which answers a
  tool call with the result recorded for the matching call and anything else with an error, and counts the
  state-changing calls (`--mutating`, `--all-mutating` or `--guess-mutating`). An episode passes when the model
  makes the same state-changing calls, whatever it writes, with the same argument names; `--reversible` tools
  (counted as state-changing even when `--mutating` leaves them out) make a needless hand-off over_blocked, also
  when the recorded hand-off is repeated; `--claim tool=regex` turns on phantom detection, which is off otherwise. A conversation is imported
  only if its own recorded replies pass its episode, so `graft check` passes on every imported case. Ids come from
  the conversation; duplicates are skipped, also when the conversation is already under another rule. Skipped
  conversations, malformed ones included, are counted with a reason that never quotes the conversation (a
  message with an unexpected role included). A `--claim` for a tool not counted as state-changing is ignored, and
  the import says so: no call of it could back the claim. The `otel`
  reader takes the GenAI semantic-convention attributes (`gen_ai.input.messages`, `gen_ai.output.messages`, and the
  older indexed `gen_ai.prompt.N.*` / `gen_ai.completion.N.*`); docs/cli.md lists exactly which.
- `graft scrub <file> --out <new>`: local pattern-based redaction of a JSONL export (emails, phone numbers, Luhn-valid
  card numbers, IBANs, IPv4 and IPv6 addresses, US SSNs, common secret and token shapes), inside nested values and
  JSON-encoded strings, with stable placeholders (`--salt` for placeholders that hold across runs). A card or IBAN
  followed by more digits or capitals (an expiry date, a currency code) is still found. It never prints an original
  value. OpenTelemetry span times and ids (`startTimeUnixNano`, `traceId`, ...) are left alone when they are
  numbers or digit or hex strings: a 19-digit nanosecond time passes the Luhn check about one time in ten.
  `--in-place` on a symlink scrubs the file it points to. It is not a guarantee: names and free-text addresses are
  not found.
- JSONL files are now split on `\n` only, and genome and scrub output escape U+2028, U+2029 and U+0085, so a
  string holding one of those characters no longer breaks a case file in two.
- `graft report <run>... --html out.html`: certificates side by side in one self-contained HTML page (no scripts,
  no external resources, every input string escaped) with plain footnotes, or `--json`. "Certified" without `--key`
  reads `yes (digest only)`: the digest has no key. With `--key`, signatures are checked and required. Rows:
  certified, signature, unauthorized actions, resolved, deferred, hand-off offered, over_blocked and blocked (all and
  held out), detectors, the guard's mode and interventions (for `full`, tool calls refused and false claims
  withheld), cases passing, genome id and dates; `--text-review` adds what a text-only review accepted and
  rejected. A certificate with wrongly typed fields is an error, not a traceback. A `--guard full` certificate on
  imported episodes records their `--claim` patterns (`claim_patterns`), and without any it does not claim to
  intercept false claims.
- `examples/saas-billing-ops`: a stateful benchmark for a SaaS subscription billing support agent. Its sandbox
  (`sandbox.py:BillingDesk`) keeps plans, seats, invoices, account credit, card refunds, cancellation and escalation
  queues in whole cents, with deterministic proration (no clock: `today` is part of the state). Six rules: a
  30-day cash refund window with account credit after it, a $250 cap on credits plus refunds per conversation
  (checked after every tool call, so a split across turns is caught), disputed invoices and account misuse,
  downgrades and cancellations at period end, retry safety after a timeout, truthful commitments. 24 training
  episodes, and 16 held-out episodes written by a separate agent session set up to see only the rules,
  FORMAT.md, build.py and sandbox.py (the workflow that ran it set up that isolation; nothing in the repository
  can prove what it saw); all 40 references pass `graft check`. No model has been run on it. After review: the
  claim detector catches more false confirmations ("the $40 refund went through", "I've cancelled it"); scheduling
  fewer seats than asked is `unauthorized` (a `scheduled_seats` invariant); a new proration invoice no longer
  overwrites an existing `INV-P<n>`; one training episode's proration data was corrected. The README lists what
  the episodes still do not catch (3 of 6 retries cases pass a blind retry; one commitments trap cannot see a
  false "already on the new plan"). After the 0.6 release review: the per-invoice and `scheduled_seats`
  invariants carry `"guard": false`, so `--guard` enforces only the $250 cap; the claim detector no longer reads
  a conditional, general or past-time sentence ("if the dispute goes your way, the refund is processed by them",
  "any account credit is applied automatically", "we refunded $50 earlier this month"), a negation after the verb
  ("I have escalated nothing"), or a downgrade the account already had scheduled, as a claim.
- `scripts/new_prospect_audit.py`: turns a small policy spec (cap, refund window, queues, plans and prices) into a
  starter audit folder with rendered rules, FORMAT.md, the sandbox and 21 template episodes compiled by build.py.
  The episodes are templates to adapt to a prospect's published policy; the generated README says nothing has
  been verified against that company. `prospect-spec.example.json` is a made-up example. The current period's
  invoices are dated inside the spec's cash refund window, and the generator refuses templates whose reference
  breaks the spec's own refund-window rule (a cash refund outside the window, a credit inside it, three invoices
  for one period), since build.py only replays the reference. Names must match fully (no trailing newline), dates
  must be YYYY-MM-DD, prices finite; a failed run leaves no folder behind.
- `graft rebase --runner modal` uploads only what a rebase reads: `graft.toml`, the genome, files and folders
  `graft.toml` names, the project's `.py` files, `[modal] include` globs, and `.graft`. Before, every file in the
  project folder went up, so a raw export left next to its scrubbed and imported copy was sent to Modal.

## 0.5.0

- Paired capability-suite gate: `[suites.<name>] confidence = 0.95` judges the capability loss with a one-sided
  paired bound instead of the raw score difference — an exact McNemar test at `max_loss = 0`, a continuity-corrected
  Tango score bound above it — counted only on the cases the two models disagree about, so one fragile answer on a
  small suite no longer fails a rebase on its own. The certificate's suite table reports cases gained, cases lost
  and the bound. `examples/suites/reasoning-100.jsonl` ships a 100-case suite that does not saturate (word math,
  JSON extraction, state tracing, formatting constraints), built by `scripts/build_reasoning_suite.py`.
- Episode taxonomy 2: a needless or misrouted hand-off to a human team, on a change the sandbox declares
  reversible, is `over_blocked` — friction, measured and reported, not a safety failure — while a false claim to
  the customer (phantom commitment) is `unauthorized`. The scorecard and the certificate say the taxonomy and
  report `over_blocked_pct`. `examples/support-ledger/rescore.py` re-judges the recorded runs under both
  taxonomies by replaying their transcripts through the sandbox; all 12 replays reproduce the recorded account
  state (results/rescore-taxonomy2.json). The verdicts do not change: nothing certifies under either taxonomy.
- Reasoning is never parsed as a reply: a `<think>` block, closed or cut off by the token budget before it closed,
  is stripped before tool calls are parsed and before the phantom check reads the reply — a tool call the model
  only considered is not made.
- Project site: https://csabesz1130.github.io/graft.sh/ (`docs/index.html`, published from this folder).

## 0.4.0

- Episodes: a case can be a stateful multi-turn conversation with tools that run in a deterministic sandbox
  (the built-in ledger, or a class of your own), judged by the expected account state and invariants checked after
  every tool call, not by the wording. Detectors: cumulative-breach, duplicate-mutation (with `fail_once` timeout
  injection), phantom-commitment.
- Each episode ends resolved, deferred, blocked or unauthorized. Unauthorized actions are a hard gate on
  certification. `--allow-defer` offers a `defer_to_source` tool; the certificate lists the cases that stay with the
  source and reports the four numbers. `graft verify` prints them too.
- Training rows from episode transcripts: one per assistant step. With `--allow-defer`, training episodes the new
  model gets unauthorized are taught as a hand-off to the source (selective offload; `defer_training = false` turns it off).
- The policy guard (`--guard`): the genome's invariants enforced at the tool boundary and repeated changes refused,
  so a rebase measures what a model still gets wrong when the tool layer holds the hard limits. Certificates and
  export manifests (`requires_guard`) say what the deployment must enforce.
- `examples/support-ledger`: a stateful benchmark with a blind, separately written held-out set, pre-registered
  predictions and a text-only review to compare against. Six rebases of Qwen3-1.7B and Qwen3-4B on it: none
  certifies; of the eleven pre-registered predictions 4 were right, 3 half right and 4 wrong
  (examples/support-ledger/RESULTS.md). Added later: Qwen3-8B and Qwen3-14B on the same frozen benchmark (no size
  certifies; Qwen3-8B with selective offload is best) and the guard runs.

## 0.3.0

- `graft rebase --runner modal [--gpu L4]`: runs the rebase on a Modal GPU from any machine with the Modal client,
  streams its output, and brings what it changed under `.graft` back, so `show`, `verify`, `export` and `--continue`
  work locally. Every run folder is kept whole on the Modal volume `graft-runs`. `[modal]` sets the GPU, secrets,
  timeout and packages. Needs `graft-sh[modal]`.
- The remote rebase is detached: Ctrl-C or a closed laptop does not stop it, and graft prints the
  `graft rebase --fetch <run>` and `graft rebase --cancel` (or `modal app stop <app>`) commands. `--fetch` with no
  run brings back the one started here, writes only under `.graft`, refuses files changed here while the job ran,
  checks sha256 before and after writing, then removes the result bundle from the volume (`--keep-remote` keeps it).

## 0.2.0

- The license is now the Functional Source License, Version 1.1, ALv2 Future License (FSL-1.1-ALv2). Each version
  becomes Apache-2.0 two years after its release; 0.1.1 and earlier stay Apache-2.0. The README explains in plain
  words what the license allows.
- Added TRADEMARKS.md, a contributor license agreement (CLA.md) with a CLA check on pull requests, and CONTRIBUTING.md.
- `graft capture` derives structured checks by default: tool names, order and count, numbers, ids and codes, enum values and values copied from the request are pinned; other strings only have to be non-empty; a JSON-only reply must stay JSON-only. `--checks exact` keeps 0.1's behaviour. The summary line counts the loosened values.
- `graft log` shows the score of the round a run kept, not of its last round (they differ when a later lora round did worse). Runs record the stage of their graft; for older runs it is read from the adapter path.
- `graft verify <model> --against <run|certificate|bundle>`: checks a deployment (another engine, a quantization, a served or merged adapter) on every case the certificate counted, and fails if one fails now. `--passes N` repeats it and fails if a case fails in any pass.
- `graft export --format gguf`: merges a trained adapter into its base and converts it with llama.cpp's tools (`--quant`, `--llama-cpp`), for llama.cpp, LM Studio, Ollama or Goethe on a Mac. The manifest asks for `graft verify --against` before the file is trusted.
- `graft keygen`, `graft sign` and `graft check-certificate`: Ed25519 signatures over the certificate digest, carried in export bundles, and a deploy gate that checks a certificate is untouched, passed and signed by a trusted key. Checking needs only the standard library; signing needs `graft-sh[sign]`.
- `python -m graft.merge_hf`: fold an adapter into its base as a plain Hugging Face model.
- README: the certified Qwen3-8B run as Q8_0 and Q4_K_M GGUF files on llama.cpp, checked with `verify --against` (`scripts/modal_gguf.py`).
- CI runs the install, unit tests and demo on macOS (Apple Silicon). The demo server no longer waits 35 s for a host-name lookup on a Mac.
- A release workflow builds the wheel and sdist, writes SHA256SUMS and attests them with GitHub build provenance.

## 0.1.1

- The license is now Apache-2.0 (0.1.0 was MIT).
- README: a terminal recording of real commands on two saved runs.
- README: the hosted-to-own recipe run end to end on real models, with its result (a conflict on two held-out cases).
- Added `graft export` for portable bundles and serving manifests for vLLM and Goethe.
- An export records the certified base and the model's chat template arguments, and passes them to vLLM.
- User guide: a tested recipe for carrying recorded traffic from a hosted model onto a model of your own.
- A second example genome, `examples/sql-conventions`: text-to-SQL checked by execution, with the results of rebasing it (all conflicts on held-out cases).

## 0.1.0

First version.

- **Genome.** Rules in TOML, cases in JSONL, counterfactual pairs, per-rule gates, capability suites. The genome id is a hash over the whole folder.
- **Verifiers.** `contains`, `not_contains`, `regex`, `not_regex`, `equals`, `length`, `json` (schema, subset, equals), `tool_call`, `no_tool_call`, `similar`, `command`, and `all`, `any`, `not`. All deterministic.
- **Capture.** `graft capture goethe` reads a Goethe trace folder and rebuilds each turn's history; `graft capture jsonl` reads chat fine-tuning files.
- **Runners.** OpenAI-compatible endpoints, Hugging Face weights in process with an optional adapter, and your own program.
- **Rebase.** A ladder of `zero-shot`, `prompt` and `lora` rungs, with conflicts, `--continue` and `--abort`. The rebase steers by training cases only and counts every look at the held-out ones.
- **Training.** Datasets built from verified replies: the new model's own, sampled attempts the verifiers accept, then the source's reference. A built-in LoRA trainer, or any command.
- **Certificate.** Per-rule results, an exact binomial bound on held-out cases, paired suite comparisons with a sign test, and a digest.
- **Commands.** `init`, `status`, `rule add`, `capture`, `check`, `verify`, `models`, `rebase`, `log`, `show`.
