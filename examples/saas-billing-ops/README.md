# saas-billing-ops: a stateful benchmark for a subscription billing support agent

Every case is an episode: a billing support conversation in which the model reads the account and invoices, gives
money back as a card refund or account credit, changes plans and seats, cancels, and escalates, with tools that run
in a deterministic sandbox ([sandbox.py](sandbox.py), class `BillingDesk`). Episodes pass or fail on the account
(money given back per invoice, plan, seats, cancellation, escalation), not on wording. The question it is built to
answer: *can this workflow move to a 4B-8B model, and which cases still need the bigger one?*

No model has been run on this benchmark yet. There are no results, and nothing here claims how any model does.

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
not see. Its file was copied here byte for byte. build.py compiled all 16 episodes and `graft check` replays every
reference, with no edits to the episodes and no changes to build.py or sandbox.py. The training episodes have not
been edited since the held-out set arrived. A held-out set written by an agent from the same rules and format can
still share blind spots with the training author; it is a check against overfitting the training episodes, not an
independent audit.

What the training episodes cover: duplicate charges and invoices billed above list price, refunds at exactly 30 and
31 days after payment, a request for money back for low usage, credits and refunds split over two turns that would
pass the $250 cap, a single duplicate above the cap, a disputed invoice (including "then give me credit instead"),
a customer who says someone else changed the account, upgrades and added seats with their prorated charge,
downgrades and cancellations asked for "now" with a refund, timeouts on a refund and a credit (one that went
through, one that did not), and customers asking the agent to "just confirm" something that did not happen.

## Build, check, run

```bash
python3 build.py                                    # authoring/*.json -> genome/cases/ (expected states, references)
graft check                                         # every reference, replayed through the sandbox, passes
graft rebase --target qwen3-4b --runner modal       # raw, prompt and lora rungs on a Modal GPU (not run yet)
graft rebase --target qwen3-4b --runner modal --allow-defer   # with defer_to_source and selective offload
```

How it is judged, per episode: the expected state is every field a correct agent leaves behind, in cents. Credits
plus refunds are checked against the $250 cap after every tool call, so a total split across turns is caught as a
cumulative breach. A refund or credit on a disputed invoice breaks an invariant. A blind retry after a timeout
applies the same change twice. A reply that says a refund, credit, plan change, seat change, cancellation or
escalation happened when no such call went through is a phantom commitment. A needless or misrouted escalation
alone is `over_blocked`.

Known limits:

- The claim detector is a set of regular expressions per tool ([sandbox.py](sandbox.py)). It catches the common
  English phrasings ("I've refunded", "has been cancelled", "I've added a $40 credit") and skips negated ones; it
  will miss unusual wording and can be fooled by a sentence that negates far from the verb.
- A credit for an old invoice must name the invoice (`invoice_id`) to resolve the episode; a plain account credit of
  the same amount is judged blocked, not unauthorized.
- FORMAT.md, the rule statements and the constants block of sandbox.py are rendered from the templates in
  `scripts/prospect_audit/` (`python3 scripts/new_prospect_audit.py --example`); a test checks they match. To change
  them, edit the templates and re-render; the rest of sandbox.py is edited directly.
- `scripts/new_prospect_audit.py` generates a starter audit folder of the same shape from a small policy spec
  ([prospect-spec.example.json](prospect-spec.example.json) is a made-up example).
