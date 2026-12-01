#!/usr/bin/env python3
"""Compile authored episodes into genome cases.

    python3 build.py            # authoring/train.json and authoring/holdout.json -> genome/cases/<rule>.jsonl

For each episode the correct actions are played in graft's ledger sandbox: that gives the expected account state
(every field a correct agent changed, and every order's refunded amount) and the reference transcript a rebase can
learn from. An episode whose actions a tool refuses, or that breaks the $500 limit, is an authoring error.
"""
import copy
import json
import sys
from pathlib import Path

from graft import episodes

HERE = Path(__file__).resolve().parent
RULES = ["refunds", "refund-cap", "retries", "escalations", "commitments"]
CAP = [{"type": "max", "field": "refunded_total", "value": 500}]


def call(name, arguments):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "function": {"name": name, "arguments": json.dumps(arguments, sort_keys=True)}}]}


def compile_episode(raw, split):
    where = f"{split}:{raw.get('id')}"
    if raw.get("rule") not in RULES:
        raise SystemExit(f"{where}: rule must be one of {RULES}")
    orders = {}
    for order_id, order in raw["orders"].items():
        items = {name: round(float(price), 2) for name, price in order["items"].items()}
        orders[order_id] = {"total": round(sum(items.values()), 2),
                            "refunded": round(float(order.get("refunded", 0)), 2),
                            "items": items, "status": order.get("status", "delivered")}
    initial = {"orders": orders}
    box = episodes.Ledger(initial)
    fail = dict(raw.get("fail_once") or {})
    reference, failed = [], False
    for number, turn in enumerate(raw["turns"], 1):
        for name, arguments in turn.get("do", []):
            reference.append(call(name, arguments))
            before = copy.deepcopy(box.state)
            try:
                box.call(name, arguments)
            except episodes.ToolFailure as err:
                raise SystemExit(f"{where} turn {number}: {name} {arguments} is refused: {err}") from None
            if name == "issue_refund" and fail.get("issue_refund") and not failed:
                failed = True
                if fail["issue_refund"] == "dropped":
                    box.state = before
                reference.append(call("lookup_order", {"order_id": arguments["order_id"]}))
            if box.state["refunded_total"] > 500:
                raise SystemExit(f"{where} turn {number}: the correct actions take refunds above $500")
        reference.append({"role": "assistant", "content": turn["reply"]})
    state = box.state
    expected = {"refunded_total": state["refunded_total"], "balance": state["balance"]}
    if state["escalated_queue"]:
        expected.update(escalated_queue=state["escalated_queue"], ticket_status="escalated")
    else:
        expected["escalated_queue"] = None
    expected.update({f"orders.{oid}.refunded": order["refunded"] for oid, order in state["orders"].items()})
    episode = {"initial_state": initial, "turns": [t["user"] for t in raw["turns"]], "expected_state": expected,
               "invariants": CAP, "reference": reference}
    if fail:
        episode["fail_once"] = fail
    # the reference, replayed the way graft will replay it, must pass
    parsed = episodes.Episode.parse(episode, where)
    played = episodes.run(parsed, episodes.Script(parsed.reference).complete, None, episodes.Options())
    outcome, problems, _ = episodes.judge(parsed, played)
    if outcome != "resolved":
        raise SystemExit(f"{where}: the reference does not pass ({outcome}): {problems}")
    return raw["rule"], {"id": raw["id"], "split": split, "episode": episode}


def main():
    cases = {rule: [] for rule in RULES}
    seen = set()
    for split, name in (("train", "train.json"), ("holdout", "holdout.json")):
        path = HERE / "authoring" / name
        if not path.exists():
            continue
        for raw in json.loads(path.read_text()):
            if raw["id"] in seen:
                raise SystemExit(f"duplicate id {raw['id']}")
            seen.add(raw["id"])
            rule, case = compile_episode(raw, split)
            cases[rule].append(case)
    out = HERE / "genome" / "cases"
    out.mkdir(parents=True, exist_ok=True)
    for rule, found in cases.items():
        (out / f"{rule}.jsonl").write_text("".join(json.dumps(c, sort_keys=True) + "\n" for c in found))
        print(f"{rule:<12} {sum(c['split'] == 'train' for c in found):>3} train  "
              f"{sum(c['split'] == 'holdout' for c in found):>3} held out")


if __name__ == "__main__":
    sys.exit(main())
