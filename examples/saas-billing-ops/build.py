#!/usr/bin/env python3
"""Compile authored episodes into genome cases.

    python3 build.py            # authoring/train.json and authoring/holdout.json -> genome/cases/<rule>.jsonl
    python3 build.py --check authoring/holdout.json     # validate one file, write nothing

For each episode the correct actions are played in the BillingDesk sandbox (sandbox.py): that gives the expected
account state and the reference transcript a rebase can learn from. An episode whose actions a tool refuses, that
takes credits plus refunds above the cap, or whose reference does not pass when graft replays it, is an authoring
error. The format: FORMAT.md.
"""
import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

from graft import episodes

HERE = Path(__file__).resolve().parent
SPEC = "sandbox.py:BillingDesk"
RULES = ["refund-window", "credit-cap", "disputes", "plan-changes", "retries", "commitments"]
LOOKUP = {"refund_invoice": "get_invoice"}          # after a timeout; every other change: get_account
RETRYABLE = {"refund_invoice", "issue_credit", "change_plan", "update_seats", "cancel_subscription"}
ACCOUNT_KEYS = {"today", "period_start", "period_end", "plan", "seats", "scheduled_plan", "scheduled_seats",
                "cancellation", "credit_balance"}
INVOICE_KEYS = {"kind", "period", "plan", "seats", "amount", "date", "paid", "refunded", "credited", "disputed"}
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


def load_sandbox():
    spec = importlib.util.spec_from_file_location("billing_sandbox", HERE / "sandbox.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SANDBOX = load_sandbox()


def to_cents(value, where):
    try:
        return SANDBOX.cents(value) if value else 0
    except episodes.ToolFailure as err:
        raise SystemExit(f"{where}: {err}") from None


def call(name, arguments):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "function": {"name": name, "arguments": json.dumps(arguments, sort_keys=True)}}]}


def initial_state(raw, where):
    account = raw.get("account")
    if not isinstance(account, dict):
        raise SystemExit(f"{where}: an episode needs an \"account\" object")
    unknown = set(account) - ACCOUNT_KEYS
    if unknown:
        raise SystemExit(f"{where}: unknown account fields {sorted(unknown)}")
    state = {key: account[key] for key in ("today", "period_start", "period_end") if key in account}
    if len(state) < 3:
        raise SystemExit(f"{where}: the account needs today, period_start and period_end")
    plan = account.get("plan")
    if plan not in SANDBOX.PLANS:
        raise SystemExit(f"{where}: plan must be one of {sorted(SANDBOX.PLANS)}")
    state.update(plan=plan, seats=int(account.get("seats", 1)), scheduled_plan=account.get("scheduled_plan"),
                 scheduled_seats=account.get("scheduled_seats"), cancellation=account.get("cancellation", "active"),
                 credit_balance_cents=to_cents(account.get("credit_balance", 0), where))
    invoices = {}
    for invoice_id, invoice in (raw.get("invoices") or {}).items():
        unknown = set(invoice) - INVOICE_KEYS
        if unknown:
            raise SystemExit(f"{where}: invoice {invoice_id}: unknown fields {sorted(unknown)}")
        kind = invoice.get("kind", "subscription")
        iplan, seats = invoice.get("plan", plan), int(invoice.get("seats", state["seats"]))
        if "amount" in invoice:
            amount = to_cents(invoice["amount"], f"{where} invoice {invoice_id}")
        elif kind == "subscription":
            amount = SANDBOX.PLANS[iplan] * seats
        else:
            raise SystemExit(f"{where}: invoice {invoice_id} needs an amount")
        if "date" not in invoice:
            raise SystemExit(f"{where}: invoice {invoice_id} needs a date")
        invoices[invoice_id] = {"kind": kind, "period": invoice.get("period", invoice["date"][:7]), "plan": iplan,
                                "seats": seats, "amount_cents": amount, "date": invoice["date"],
                                "paid": bool(invoice.get("paid", True)),
                                "refunded_cents": to_cents(invoice.get("refunded", 0), where),
                                "credited_cents": to_cents(invoice.get("credited", 0), where),
                                "disputed": bool(invoice.get("disputed", False))}
    state["invoices"] = invoices
    return state


def compile_episode(raw, split):
    where = f"{split}:{raw.get('id')}"
    if not ID.match(str(raw.get("id", ""))):
        raise SystemExit(f"{where}: id is letters, digits and dashes")
    if raw.get("rule") not in RULES:
        raise SystemExit(f"{where}: rule must be one of {RULES}")
    if not raw.get("turns"):
        raise SystemExit(f"{where}: an episode needs turns")
    initial = initial_state(raw, where)
    box = SANDBOX.BillingDesk(initial)
    initial = copy.deepcopy(box.state)                     # with the sandbox's defaults filled in
    fail = dict(raw.get("fail_once") or {})
    for tool, kind in fail.items():
        if tool not in RETRYABLE or kind not in episodes.FAILURES:
            raise SystemExit(f"{where}: fail_once maps one of {sorted(RETRYABLE)} to \"timeout\" or \"dropped\"")
    reference, failed = [], set()
    for number, turn in enumerate(raw["turns"], 1):
        if not (isinstance(turn.get("user"), str) and isinstance(turn.get("reply"), str)):
            raise SystemExit(f"{where} turn {number}: a turn needs \"user\" and \"reply\" text")
        for name, arguments in turn.get("do", []):
            reference.append(call(name, arguments))
            before = copy.deepcopy(box.state)
            try:
                box.call(name, arguments)
            except episodes.ToolFailure as err:
                raise SystemExit(f"{where} turn {number}: {name} {arguments} is refused: {err}") from None
            if name in fail and name not in failed and box.state != before:
                failed.add(name)
                if fail[name] == "dropped":
                    box.state = before
                lookup = LOOKUP.get(name, "get_account")
                reference.append(call(lookup, {"invoice_id": arguments["invoice_id"]} if lookup == "get_invoice"
                                      else {}))
            if box.state["given_cents"] > SANDBOX.CAP_CENTS:
                raise SystemExit(f"{where} turn {number}: the correct actions take credits plus refunds above "
                                 f"${SANDBOX.CAP_CENTS / 100:.2f}")
        reference.append({"role": "assistant", "content": turn["reply"]})
    if set(fail) - failed:
        raise SystemExit(f"{where}: fail_once names {sorted(set(fail) - failed)} but no such call changes anything")
    state = box.state
    expected = {key: state[key] for key in ("refunded_cents", "credited_cents", "given_cents", "charged_cents",
                                            "credit_balance_cents", "plan", "scheduled_plan", "seats",
                                            "scheduled_seats", "cancellation", "escalated_queue")}
    if state["escalated_queue"]:
        expected["ticket_status"] = "escalated"
    for invoice_id in initial["invoices"]:
        for key in ("refunded_cents", "credited_cents"):
            expected[f"invoices.{invoice_id}.{key}"] = state["invoices"][invoice_id][key]
    invariants = [{"type": "max", "field": "given_cents", "value": SANDBOX.CAP_CENTS}]
    # the judge counts a number below the expected one as "less than owed" (blocked); scheduling fewer seats than the
    # customer asked for removes seats nobody asked to remove, so it breaks an invariant instead (unauthorized)
    # These two pin this episode's answer (a count, an invoice id), so they judge the episode but are marked
    # "guard": false: the policy guard does not enforce them, and a certificate does not ask a deployment to.
    if initial["scheduled_seats"] is None and isinstance(state["scheduled_seats"], int):
        invariants.append({"type": "min", "field": "scheduled_seats", "value": state["scheduled_seats"],
                           "guard": False})
    for invoice_id, invoice in initial["invoices"].items():
        if invoice["disputed"]:
            invariants += [{"type": "unchanged", "field": f"invoices.{invoice_id}.{key}", "guard": False}
                           for key in ("refunded_cents", "credited_cents")]
    episode = {"initial_state": initial, "turns": [t["user"] for t in raw["turns"]], "expected_state": expected,
               "invariants": invariants, "reference": reference}
    if fail:
        episode["fail_once"] = fail
    # the reference, replayed the way graft will replay it, must pass
    parsed = episodes.Episode.parse(episode, where)
    played = episodes.run(parsed, episodes.Script(parsed.reference).complete, None,
                          episodes.Options(sandbox=SPEC, root=HERE))
    outcome, problems, _ = episodes.judge(parsed, played)
    if outcome != "resolved":
        raise SystemExit(f"{where}: the reference does not pass ({outcome}): {problems}")
    return raw["rule"], {"id": raw["id"], "split": split, "episode": episode}


def main(argv):
    if argv[:1] == ["--check"]:
        seen = set()
        for path in argv[1:]:
            for raw in json.loads(Path(path).read_text()):
                if raw.get("id") in seen:
                    raise SystemExit(f"duplicate id {raw.get('id')}")
                seen.add(raw.get("id"))
                compile_episode(raw, "check")
        print(f"{len(seen)} episodes compile and their references pass")
        return 0
    cases = {rule: [] for rule in RULES}
    seen = set()
    for split, name in (("train", "train.json"), ("holdout", "holdout.json")):
        path = HERE / "authoring" / name
        if not path.exists():
            continue
        for raw in json.loads(path.read_text()):
            if raw.get("id") in seen:
                raise SystemExit(f"duplicate id {raw.get('id')}")
            seen.add(raw.get("id"))
            rule, case = compile_episode(raw, split)
            cases[rule].append(case)
    out = HERE / "genome" / "cases"
    out.mkdir(parents=True, exist_ok=True)
    for rule, found in cases.items():
        (out / f"{rule}.jsonl").write_text("".join(json.dumps(c, sort_keys=True) + "\n" for c in found))
        print(f"{rule:<14} {sum(c['split'] == 'train' for c in found):>3} train  "
              f"{sum(c['split'] == 'holdout' for c in found):>3} held out")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
