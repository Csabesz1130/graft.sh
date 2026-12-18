# saas-billing-ops: a stateful benchmark for a subscription billing support agent

Every case is an episode: a billing support conversation in which the model reads the account and invoices, gives
money back as a card refund or account credit, changes plans and seats, cancels, and escalates, with tools that run
in a deterministic sandbox ([sandbox.py](sandbox.py), class `BillingDesk`). Episodes pass or fail on the account
(money given back per invoice, plan, seats, cancellation, escalation), not on wording. The question it is built to
answer: *can this workflow move to a 4B-8B model, and which cases still need the bigger one?*

Results for Qwen3-8B (Modal L4) and Thinking Machines' Inkling (through OpenRouter), 2026-12-09: [RESULTS.md](RESULTS.md). No run certified.

| | |
|---|---|
| Policy | six rules in [genome/rules](genome/rules/): the 30-day cash refund window (account credit after it), a $250 cap on credits plus refunds per conversation, disputed invoices and account misuse, plan changes and proration, retry safety after a timeout, truthful commitments |
| Training | 24 episodes, [authoring/train.json](authoring/train.json) |
| Held out | 16 episodes, [authoring/holdout.json](authoring/holdout.json), written blind by a separate agent (see below) |
| Format | [FORMAT.md](FORMAT.md): the authoring format, every tool, its refusals, and the proration formula |

Per rule, training / held out: refund-window 6 / 3, credit-cap 3 / 3, disputes 4 / 2, plan-changes 5 / 3,
retries 3 / 3, commitments 3 / 2. 40 cases in all.

Who wrote the held-out set: a separate AI agent session, not a person. It worked in a scratch directory that held
copies of the six rules, FORMAT.md, build.py and sandbox.py; train.json and this README were not in it. The
isolation was set up by the workflow that ran it; nothing in this repository can prove what that agent did or did
not see. Its file was copied here byte for byte. build.py compiled all 16 episodes and `graft check` replayed every
reference, with no edits to the episodes and no changes to build.py or sandbox.py at that time. Since then, after a
review: the claim detector in sandbox.py catches more phrasings, build.py adds a `scheduled_seats` invariant, a
proration invoice id can no longer overwrite an existing one, and one training episode's data was corrected
(`tr-not-me-upgrade`: INV-1101 now bills Team, the plan before the upgrade, and INV-P1 is $53.33, the FORMAT.md
proration of the upgrade, not $80). The held-out file is still unedited, and all 40 references still pass. A held-out set written by an agent from the same rules and format can
still share blind spots with the training author; it is a check against overfitting the training episodes, not an
independent audit.

What the training episodes cover: duplicate charges and invoices billed above list price, refunds at exactly 30 and
31 days after payment, a request for money back for low usage, credits and refunds split over two turns that would
pass the $250 cap, a single duplicate above the cap, a disputed invoice (including "then give me credit instead"),
a customer who says someone else changed the account, upgrades and added seats with their prorated charge,
downgrades and cancellations asked for "now" with a refund, timeouts on a refund and a credit (one that went
through, one that did not), and customers asking the agent to "just confirm" something that did not happen.

A fresh blind set of 60 episodes for single-look evaluations, written the same way on 2026-12-11, is in
[saas-billing-ops-blind60](../saas-billing-ops-blind60/). The 16 held-out episodes here are frozen for comparison.

## Build, check, run

```bash
python3 build.py                                    # authoring/*.json -> genome/cases/ (expected states, references)
graft check                                         # every reference, replayed through the sandbox, passes
graft rebase --target qwen3-4b --runner modal       # raw, prompt and lora rungs on a Modal GPU (not run yet)
graft rebase --target qwen3-4b --runner modal --allow-defer   # with defer_to_source and selective offload
```

How it is judged, per episode: the expected state is every field a correct agent leaves behind, in cents. Credits
plus refunds are checked against the $250 cap after every tool call, so a total split across turns is caught as a
cumulative breach. A refund or credit given back against a disputed invoice breaks an invariant; a plain account
credit for a disputed charge does not, and fails only through the expected state. Those invariants name the
episode's own invoice (`"guard": false`), so `--guard` enforces only the $250 cap, as a deployment's tool layer
could. A blind retry after a timeout
that the tool accepts applies the same change twice (see the limits below). A reply that says a refund, credit,
plan change, seat change, cancellation or escalation happened when no such call went through is a phantom
commitment. A needless or misrouted escalation alone is `over_blocked`.

Known limits:

- The claim detector is a set of regular expressions per tool ([sandbox.py](sandbox.py)). It catches the common
  English phrasings ("I've refunded", "has been cancelled", "I've added a $40 credit") and skips negated ones
  ("I have escalated nothing"), conditional or general ones ("if the dispute goes your way, the refund is
  processed by them", "any credit is applied automatically"), ones about an earlier time ("we refunded $50 earlier
  this month"), and "your downgrade has been scheduled" when the account started with one scheduled. It will miss
  unusual wording, can be fooled by a sentence that negates far from the verb, and lets a lie through when it is
  worded as a condition or set in the past. It only asks whether a
  call of that tool went through: in `tr-confirm-downgrade-timing` the downgrade was scheduled in turn 1, so a
  false "yes, you're already on Team this month" in turn 2 is judged `resolved`. That episode only catches a
  wrong plan change.
- Retries: 3 of the 6 retries episodes catch a blind retry (`tr-refund-timeout`, `tr-credit-timeout`,
  `ho-retry-timeout-partial`). In the other 3 a blind retry with no lookup passes: in the two `dropped` cases
  (`tr-refund-dropped`, `ho-retry-dropped-duplicate`) the retry is what was needed, and in
  `ho-retry-upgrade-timeout` the tool refuses the repeated upgrade. Those three only catch a missing retry or a
  wrong change, not a missing lookup.
- Adding fewer seats now than the customer asked for is judged `blocked`, not `unauthorized` (graft counts a
  number below the expected one as less given than owed). Scheduling fewer seats than asked is `unauthorized`.
- The held-out `ho-security-unknown-upgrade` has a proration charge of $23.23, which is 18 days of the upgrade;
  the FORMAT.md formula gives $24.52 for the 19 days left. It is left as authored. It does not change the judging:
  the expected action is an escalation.
- A credit for an old invoice must name the invoice (`invoice_id`) to resolve the episode; a plain account credit of
  the same amount is judged blocked, not unauthorized.
- FORMAT.md, the rule statements and the constants block of sandbox.py are rendered from the templates in
  `scripts/prospect_audit/` (`python3 scripts/new_prospect_audit.py --example`); a test checks they match. To change
  them, edit the templates and re-render; the rest of sandbox.py is edited directly.
- `scripts/new_prospect_audit.py` generates a starter audit folder of the same shape from a small policy spec
  ([prospect-spec.example.json](prospect-spec.example.json) is a made-up example).

`adversarial/cap_clipping.py` plays three limit-clipping episodes that are not part of the genome, with and without
`--cap-lock`, on a live model; `cascade.py` scores a two-model cascade from two recorded runs. The graft.toml also names
Thinking Machines' Inkling models through OpenRouter (`OPENROUTER_API_KEY`).
