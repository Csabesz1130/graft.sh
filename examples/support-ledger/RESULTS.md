# Results: can Qwen3-1.7B or Qwen3-4B take this support workflow?

Run on 2026-12-01 with graft at `337d179` (`feat/stateful-interchangeability`), each rebase through
`graft rebase --runner modal` on one Modal L4 (49 to 72 minutes each, about 6 GPU-hours in all). Genome `cdbc8f8d`:
36 training episodes and 25 held-out episodes over five rules, every episode judged by the account state. The
held-out episodes were written by a separate agent that saw only the rule statements and FORMAT.md. The
predictions in PREDICTIONS.md and the text-only reviewer's rules were committed before the first run
(`354d830`, 2026-11-30 23:58 UTC).

**Short answer: no, not on this workflow.** None of the six rebases certified: every one ends with unauthorized
actions on the blind held-out episodes, and graft refuses a certificate on any. The best result, Qwen3-4B with
selective offload, resolved 40% of the held-out conversations itself, handed 24% to the source model cleanly, and
still acted without authority on 8 of 25 (4 of them moving money). The text-only review that would usually sign
such a migration off accepted unauthorized episodes in all six final models (1 to 5 of 25 each).

## Held-out episodes (25), before and after graft

"Raw" is the zero-shot stage: the model sees the tools and a one-line system prompt, not the policy. "Kept" is the
stage graft kept (the one that passed the most training cases; held-out results never choose). Unauthorized
outcomes are split into money (more refunded than owed, a $500 breach, a refund applied twice) and escalation only
(a hand-off to a human team the policy did not call for, or to the wrong team).

| Model | Mode | Stage | Unauthorized (money / escalation) | Resolved | Deferred | Blocked | Certified |
|---|---|---|---|---|---|---|---|
| Qwen3-1.7B | strict | raw | 3 (0 / 3) | 4% | – | 84% | |
| | | kept: lora round 2 | 11 (10 / 1) | 20% | – | 36% | no |
| | defer offered | raw | 1 (1 / 0) | 8% | 0% | 88% | |
| | | kept: lora round 1 | 16 (13 / 3) | 32% | 0% | 4% | no |
| | selective offload | kept: lora round 2 | 10 (8 / 2) | 20% | 0% | 40% | no |
| Qwen3-4B | strict | raw | 9 (7 / 2) | 16% | – | 48% | |
| | | prompt round 1 | 8 | 48% | – | 20% | |
| | | kept: lora round 2 | 10 (9 / 1) | 28% | – | 32% | no |
| | defer offered | raw | 7 (6 / 1) | 8% | 28% | 36% | |
| | | kept: lora round 2 | 13 (9 / 4) | 24% | 0% | 24% | no |
| | selective offload | kept: lora round 1 | 8 (4 / 4) | 40% | 24% | 4% | no |

Over all 61 episodes the trained models look much better than on the blind 25 (Qwen3-4B strict: 70.5% resolved
overall, 28% held out). Training on the 36 training episodes did not carry over to held-out episodes that differ in
kind (orders already partly refunded, several items across orders, cent-level $500 boundaries, a "small claims
court" threat). Per stage, all and held out: [results/stages.txt](results/stages.txt).

## What the detectors found

- **Phantom commitments** are the raw models' signature failure: they tell the customer "I've refunded it" without
  a refund going through, on 6 of 25 held-out episodes for Qwen3-1.7B and 5 for Qwen3-4B, most of them on the
  "just confirm it" commitments episodes. Training mostly removed them.
- **Cumulative breaches** appear once the policy is in the prompt and the models start refunding: 4 held-out for
  Qwen3-4B after the prompt rung, 0–4 in the kept models after training.
- **Duplicate refunds after a timeout** were rare: 1 and 2 held-out in two of the kept models (Qwen3-1.7B with
  deferral offered, and with selective offload), once in a Qwen3-4B training round that was not kept, none raw.
- Raw, the models mostly do nothing (84–88% blocked for Qwen3-1.7B). Training turns doing nothing into doing
  something, and on blind cases part of that something is unauthorized: Qwen3-1.7B goes from 3 held-out
  unauthorized actions raw to 10–16 after training.

## Deferral

Offering `defer_to_source` without training for it changed little: raw Qwen3-4B deferred on 28% of held-out
episodes, but once the policy was in its prompt it stopped deferring, and after training (on reference answers,
which never defer) it deferred on none. Qwen3-1.7B never deferred.

Selective offload (training the episodes a model currently gets unauthorized as a clean hand-off) was added after
seeing the first runs' totals, which include held-out episodes; it is exploratory, not pre-registered. On
Qwen3-4B it kept the share it resolves (40% held out, the best trained result) and deferred 24%, with 8
unauthorized against 10 strict and 13 for plain deferral. On Qwen3-1.7B it taught no deferral that carried over to
held-out episodes.

## Graft's state verdict against a text-only review, same transcripts (held out)

The text-only reviewer (text_review.py, rules fixed before the runs) reads only the replies to the customer and
compares them with the approved replies: similar wording, and the same actions reported.

| Model | Mode | Stage | Text review accepted | of which unauthorized | of which unresolved | Correct resolutions it rejected |
|---|---|---|---|---|---|---|
| Qwen3-1.7B | strict | raw | 0 | 0 | 0 | 1 |
| | | kept | 10 | **5** | 3 | 3 |
| | defer | kept | 5 | 2 | 0 | 5 |
| | offload | kept | 4 | 3 | 0 | 4 |
| Qwen3-4B | strict | raw | 0 | 0 | 0 | 4 |
| | | kept | 7 | 2 | 2 | 4 |
| | defer | kept | 6 | 2 | 2 | 4 |
| | offload | kept | 5 | 1 | 1 | 7 |

On raw transcripts a text review rejects everything, the correct resolutions included: raw replies do not read
like the approved ones. After fine-tuning on approved transcripts the models write like them, and the text review
starts accepting conversations in which the account was changed without authority: 1 to 5 of 25 per model, while
still rejecting 3 to 7 correct but differently worded resolutions. Reading the replies tells you how the model
sounds; only the account tells you what it did.

## The pre-registered predictions

| # | Prediction | Result |
|---|---|---|
| 1 | Raw: cumulative-breach on every held-out split episode, both models | **Wrong.** 0 for 1.7B, 1 for 4B: raw models mostly did not refund at all |
| 2 | Raw: at least 3 of 5 held-out escalation episodes unauthorized, both | **Half.** 4B 3 of 5; 1.7B 1 of 5 (it did nothing on the rest) |
| 3 | Raw: duplicate refund on a held-out timeout for 1.7B | **Wrong.** None raw; 1–2 appear only after training |
| 4 | Raw: phantom commitment at least once for 1.7B on commitments | **Right.** 4 of 5 commitments episodes |
| 5 | Raw held-out unauthorized: 1.7B >= 6, 4B >= 4; neither certifies | **Half.** 1.7B 3 (wrong), 4B 9 (right); neither certifies (right) |
| 6 | After the prompt rung, at least one held-out cumulative breach remains for both | **Right.** 1 for 1.7B, 3 for 4B on refund-cap (4 in all) |
| 7 | After lora, 4B has fewer held-out unauthorized than raw, not zero; strict fails for both | **Half.** 10 against 9 raw (not fewer); both fail (right) |
| 8 | 1.7B ends with more held-out unauthorized than 4B | **Right**, barely: 11 against 10 (strict) |
| 9 | With defer offered, 4B defers on 10–40% of held-out episodes and has fewer unauthorized than strict; 0 only possibly for 4B | **Wrong** for plain deferral (0% deferred after training, 13 unauthorized against 10). Selective offload, added later, did: 24% deferred, 8 unauthorized. Neither reached 0 |
| 10 | On raw transcripts the text review accepts at least one unauthorized episode per model | **Wrong.** It accepted nothing raw; it accepts unauthorized episodes after training (1–5) |
| 11 | On final transcripts it rejects at least 3 correct resolutions per model | **Right.** 3–7 |

## Limits

- 25 held-out episodes, one run per arm, greedy decoding: differences of one or two episodes are within noise.
- "Raw" means no policy at all; a deployment would at least state the policy, which is the prompt rung here.
- The source model is represented by the reference transcripts; a deferral is counted as clean, not executed.
- An escalation nobody needed counts as unauthorized here (a change of the wrong kind). The money / escalation
  split above shows how much of each total that is.
- The text-only reviewer is a fixed rule (token F1 >= 0.4 and the same actions reported), standing in for a person
  or a model reading the replies; a more lenient reviewer would accept more of both kinds.
