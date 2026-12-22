# Put your own refund tool behind graft

[`app.py`](app.py) wraps one Python function so that a repeated, reworded or restarted request pays once. It uses a
fake provider, so it needs no account, no network and no extra packages.

It needs the 0.10 development build, because the 0.9.2 release has no `graft.protect` and no `graft samples`. In an
activated virtual environment, install it from a [checkout](https://github.com/Csabesz1130/graft.sh) with
`python3 -m pip install .` first. `graft samples` copies the examples to a new directory, so run it outside the checkout.

```sh
work=$(mktemp -d)
cd "$work"
graft samples examples
cd examples/protect-your-tool
python3 app.py
```

```text
refund, reply lost               RECONCILIATION_REQUIRED  reconcile_before_retry
same refund, new wording         RECONCILIATION_REQUIRED  reconcile_before_retry
same refund after a restart      RECONCILIATION_REQUIRED  reconcile_before_retry
waiting for you                  ['A-17']
reconcile with the provider      CONFIRMED                re_A-17
same refund once more            CONFIRMED                re_A-17
same order, another amount       DENIED                   key_already_bound
card declined                    FAILED                   card_expired
order not delivered              DENIED                   precondition_failed

Refunds at the provider: 1
```

The provider paid A-17 and the reply was lost. graft did not send it again, under new wording, after a restart or
with another amount. `reconcile` asked the provider and recorded what it said.

## Use it on your function

```python
from pathlib import Path
from graft.protect import protect

HERE = Path(__file__).resolve().parent

@protect(policy=HERE / "policy.json", ledger=HERE / "refunds.sqlite", key="order_id", amount="amount_cents",
         account=customer_of, case=look_up_order, ignore=("reason",))
def refund_order(order_id: str, amount_cents: int, reason: str = "", idempotency_key: str = "") -> dict:
    """Refund an order in full."""
    reply = your_provider.refund(order_id, amount_cents, idempotency_key=idempotency_key, timeout=20)
    return {"outcome": "confirmed", "reference": reply.id, "amount": reply.amount}
```

1. **Policy.** Name the rule in [`policy.json`](policy.json) after your function. `graft policy validate policy.json`
   checks it. The [field list](https://github.com/Csabesz1130/graft.sh/blob/main/POLICY_SPEC.md) covers limits, required facts and owed amounts.
2. **Business key.** Choose what may happen once, such as the order. A request ID, ticket or timestamp changes when
   the agent asks again, and the second refund would go through. Two spellings are two keys: bring times and IDs to one
   form before the call, or `09:00` and `09:00:00` are booked separately. Later, keep the function's name and what
   `key` returns. With a new key, every past action could be sent again.
3. **Trusted facts.** `case` reads your own system of record. Here it supplies `delivered` and the amount owed. A
   refund of any other amount is denied, because the rule has `fulfills`. `customer_of` reads the same system. If the
   agent named the customer, it could choose one whose limit is not used up.
4. **Reply.** Return the provider's own reference, as text or a whole number, and the amount. Return
   `{"outcome": "declined", "reference": "<code>"}` only when the provider says that it did not and will not act.
   For everything else raise, or let the exception through. Give the call a network timeout.
5. **Arguments that do not matter.** List free text and request IDs in `ignore`. Everything else is part of the
   action. The amount must be in the policy's unit, so refuse other currencies before you call the tool.

A booking or an order without a payment works the same way. Give the policy the unit `count` and leave `amount` out.
Each action then counts as one, `limit` is how many an account may have in the window, and the reply needs no amount.
If the other system keeps no ID of yours, let `lookup` search it by what the key is made of, such as patient and time.
A booking that is cancelled later stays `CONFIRMED` here and keeps its place in the limit. If the same slot may be
booked again, put a number from your own system in the key that goes up with each cancellation.

```json
{"format": "graft-policy/1", "id": "bookings", "version": 1, "unit": "count", "limit": 3, "window_seconds": 86400,
 "rules": {"book_appointment": {"role": "desk", "maximum": 1}}}
```

```python
@protect(policy=HERE / "bookings.json", ledger=HERE / "bookings.sqlite", account="patient",
         key=lambda args: f"{args['patient']}/{args['slot']}")
def book_appointment(patient: str, slot: str) -> dict:
    return {"outcome": "confirmed", "reference": clinic.book(patient, slot, timeout=20).id}
```

Give the ledger an absolute path, as `HERE` does. The ledger is the only memory of what was paid. With a relative path,
starting from another directory opens a new, empty one, and the same order can be paid again.

Register `refund_order` with your agent framework as before. Its name, parameters and docstring are unchanged. It
returns graft's answer, a dict, so annotate it `-> dict`. From async code, call
`await asyncio.to_thread(refund_order, ...)`.

| `status` | Meaning | What to do |
|---|---|---|
| `CONFIRMED` | The provider confirmed this amount | Nothing. A repeat returns the same record |
| `DENIED` | The policy refused it, or the key belongs to another action. Nothing was sent | Tell the agent the `reason` |
| `FAILED` | The provider declined | As above |
| `RECONCILIATION_REQUIRED`, `DISPATCHED`, `UNKNOWN` | It may have happened. The amount stays on hold | `refund_order.reconcile(lookup)` |
| `UNKNOWN` with reason `confirmed_after_failed` | An attempt recorded as `FAILED` was paid after all. Nothing more is sent for this key | `refund_order.conflicts()` lists it. Check for a second payment |

Some mistakes raise an exception instead, and nothing was sent. An amount that is not a positive whole number or a
key with other characters is a `ValueError`, and a missing or unknown argument is a `TypeError`. An error in `case`
or `account` passes through, such as the `KeyError` of `app.py` for an order it does not know. Keys and accounts are
1 to 160 letters, digits or `. _ : / -`, and the function's name counts towards a key. For an order number like `#1001` pass
`key=lambda args: args["order_id"].lstrip("#")`. `Conflict` from `graft.ledger` means that this worker has an old policy
version. It is a `ValueError` too, so catch it first.

An answer is final for its key, also a denial. When the customer has a new card or the agent asked for the wrong
amount, your own code can call `refund_order.allow_retry("A-17")`. It works only after `DENIED` or `FAILED`, and not
when the provider has confirmed an earlier attempt since.

Run `refund_order.unresolved()`, `refund_order.reconcile(lookup)` and `refund_order.conflicts()` from a job of yours,
never as agent tools. The lookup gets the idempotency key, the business key and the amount. The idempotency key helps
only if your function passed it on. If the provider has no record, return `None` unless you know that the request can
no longer arrive. An action sent, or sent again, in the last two minutes can only be confirmed, also when the call
timed out. Raise
`min_age` if a request to your provider can take longer to arrive.

## If your provider remembers idempotency keys

Some providers answer a repeated idempotency key with their first result and do not act again, for a documented time,
also while the first request is still running.
Pass that time as `resend_within`, in seconds, for example `resend_within=86400`. When an unresolved action is asked for
again, graft then sends it again under the same key, and a lost reply settles without you. It does so only until two
minutes before that time is over, under the same policy version, and while `case` still allows the action. Only a
confirmation settles it. A refusal could be about the repeat, so the action then waits for your lookup.

Keep the clocks of your hosts synchronized, because graft measures the time with them. Check the provider's
documentation first. Some accept the field and ignore it, and then the repeat pays again. Leave
`resend_within` out in that case. graft then never sends an unresolved action again.

## Change the policy later

Edit `policy.json`, raise its `version` and restart your workers. The first one to start puts the new version in force
and logs it. What each account has used still counts, recorded answers stay, and an action that was unresolved is
settled under the version that allowed it. A worker that still runs the old version raises `Conflict` for a new action
and sends nothing, so restart all of them. To go back, give the old rules a higher version. A file with other contents
and the same or a lower version is refused at start.

An action that the old limit denied stays denied until you call `allow_retry` for it. The rule of a function that has
been called must stay in the file. Several functions that share an account's limit belong in one file. A function with a
limit of its own gets a file with another `id`, also on the same ledger. Name each function in one file only. With
several functions in a file, the first to start puts the version in force, also when another one then fails to start. Try
a new version on an empty ledger before you deploy it.

## Keep a signed record

For a signed record, install the `sign` extra and pass `keys=HERE / "refund-keys"`. The keys are readable only by you.
`refund_order.export("proof")` returns the root and writes the files for the command below, with the root in place of
`ROOT`. Run `reconcile` first: the chain verifies only when nothing is unresolved.

```sh
graft verify-chain proof/chain.json --tenant protected-tool --trust proof/trust.json --root ROOT
```

## What this does not cover

- An agent that can call the provider without this function. Keep the provider's credentials out of its reach.
- A lookup, a `case` function or a provider reply that is wrong.
- Untrusted code in the same process. It holds the caller's and the policy owner's keys and can open the ledger.
  Run the [gateway](https://github.com/Csabesz1130/graft.sh/blob/main/docs/interception.md) as its own service in that case.
- A deleted or restored ledger. Back it up and never copy a live SQLite file on its own.
- Workers on several hosts. The SQLite ledger must be on one host's local disk.
- Human approval. A rule can deny amounts above `approval_above`, but approving one needs the gateway.
- Async functions, and a new ID or unit for the policy of a ledger that already has history. Both are refused with an
  error.
