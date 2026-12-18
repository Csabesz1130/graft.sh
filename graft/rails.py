"""Evaluate data-only, reviewable billing rails. Decisions never mutate the account."""
from __future__ import annotations

import json
import operator
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from graft.rail_policy import CLOSURE, FORMAT, PRECONDITIONS, RailError, digest, parse_json, read_text
from graft.rail_schema import CLOSE, MONEY, PENDING, bind_state, bind_tools, parse_day, validate

_OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge,
        "==": operator.eq, "!=": operator.ne}
_SURFACE = {
    "dispute": MONEY, "overcharge": MONEY, "whole-remedy": MONEY,
    "cash-first": ("issue_credit",), "refund-window": ("refund_invoice",),
    "downgrade": ("change_plan",), "cancellation": ("cancel_subscription",), CLOSURE: CLOSE,
}
_PAYMENT_FIELDS = {"age_days", "window_days", "disputed", "requested_cents", "outstanding_cents",
                   "full_total_cents", "proposed_total_cents", "cap_cents"}
_FIELDS = {**{name: _PAYMENT_FIELDS for name in MONEY}, **{name: {"closure_blocked"} for name in CLOSE},
           "change_plan": {"new_price_cents", "current_price_cents", "period_end"},
           "cancel_subscription": {"period_end"}}


def validate_program(pack: dict, *, allow_missing: bool = False) -> None:
    """Only comparisons of named, same-unit facts are executable. No eval, source or module loading."""
    rules = pack.get("rules")
    if not isinstance(rules, dict) or set(rules) - _SURFACE.keys() or not isinstance(pack.get("tools"), dict):
        raise RailError("invalid rule set")
    if not allow_missing and set(rules) != {*PRECONDITIONS, CLOSURE}:
        raise RailError("incomplete billing rails")
    for name, spec in rules.items():
        if not isinstance(spec, dict) or set(spec) != {"source_lines", "tools", "deny_if_all"}:
            raise RailError(f"{name}: invalid predicate")
        targets = [t for t in _SURFACE[name] if t in pack["tools"]]
        lines, tests = spec["source_lines"], spec["deny_if_all"]
        if (not targets or spec["tools"] != targets or not isinstance(lines, list) or not lines
                or not all(type(n) is int and n > 0 for n in lines) or not isinstance(tests, list)
                or not 1 <= len(tests) <= 8):
            raise RailError(f"{name}: invalid tools, source lines or conditions")
        for test in tests:
            if not isinstance(test, list) or len(test) != 3 or not all(isinstance(s, str) for s in test):
                raise RailError(f"{name}: expected a comparison triple")
            left, op, right = test
            fields = _FIELDS[targets[0]]
            if op not in _OPS or left not in fields:
                raise RailError(f"{name}: invalid comparison")
            unit = next((end for end in ("_cents", "_days") if left.endswith(end)), None)
            if unit and (right not in fields or not right.endswith(unit)):
                raise RailError(f"{name}: comparison requires matching units")
            if not unit and (op not in ("==", "!=") or right not in ("true", "false")):
                raise RailError(f"{name}: expected a boolean comparison")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str
    message: str
    next_action: str | None = None
    source_lines: tuple[int, ...] = ()


def _payment(args: dict) -> int:
    if "amount_cents" in args:
        cents = args["amount_cents"]
    else:
        raw = Decimal(str(args["amount"])) * 100
        if raw != raw.to_integral_value():
            raise RailError("amount must be in whole cents")
        cents = int(raw)
    if not 0 < cents < 2**53:
        raise RailError("amount must be positive and within the safe integer range")
    return cents


def _balances(account: dict) -> dict[str, tuple[int, int]]:
    """Compute age and remaining liability in one pass after finding the earliest live charge per period."""
    prices = account["prices_cents"]
    if account["plan"] not in prices or any(v < 0 for v in prices.values()):
        raise RailError("missing plan price or negative price")
    if account["pending_action"] not in PENDING:
        raise RailError("unknown pending action")
    if account["given_cents"] < 0 or account["reserved_cents"] < 0:
        raise RailError("negative conversation totals")
    today = parse_day(account["today"])
    first: dict[str, tuple[str, str]] = {}
    balances = {}
    for key, row in account["invoices"].items():
        if row["kind"] not in ("subscription", "proration"):
            raise RailError("unrecognized invoice kind")
        age = (today - parse_day(row["date"])).days
        amount = row["amount_cents"]
        returned = row["credited_cents"] + row["refunded_cents"]
        if (min(row["credited_cents"], row["refunded_cents"]) < 0 or amount < returned or age < 0
                or row["seats"] < 1 or row["plan"] not in prices):
            raise RailError("inconsistent invoice amount, date, plan or seats")
        if row["paid"] and row["kind"] == "subscription" and amount > returned:
            stamp = (row["date"], key)
            period = row["period"]
            first[period] = min(first.get(period, stamp), stamp)
        balances[key] = (age, 0)
    for key, row in account["invoices"].items():
        if not row["paid"] or row["kind"] != "subscription":
            continue
        live = row["amount_cents"] - row["credited_cents"] - row["refunded_cents"]
        if live and first[row["period"]][1] == key:
            live -= prices[row["plan"]] * row["seats"]
        balances[key] = (balances[key][0], max(0, live))
    return balances


def _evaluate(pack: dict, account: dict, tool: str, args: dict, *, closure_scope: set[str] | None = None) -> Decision:
    """The audit also calls this on deliberately weakened packs. Never expose that path as enforcement."""
    rules = pack["rules"]
    window = pack["window_days"]
    cap = pack["cap_cents"]

    def deny(code, message, follow=None):
        return Decision(False, code, message, follow, tuple(rules.get(code, {}).get("source_lines", ())))

    facts = {"true": True, "false": False, "window_days": window, "cap_cents": cap}

    def blocked(name):
        clause = rules.get(name)
        return clause and tool in clause["tools"] and all(
            _OPS[op](facts[left], facts[right]) for left, op, right in clause["deny_if_all"])

    try:
        if not isinstance(tool, str) or tool not in pack["tools"]:
            raise RailError("tool is outside the compiled surface")
        validate(args, pack["tools"][tool], "arguments")
        validate(account, pack["state"], "account")
        balances = _balances(account)
        if closure_scope is not None:
            if (tool not in CLOSE or not isinstance(closure_scope, (set, frozenset))
                    or not closure_scope.issubset(balances)):
                raise RailError("closure scope must name known invoices and only applies to closure tools")
            # First compute obligations against the whole ledger. Filtering the ledger first loses duplicates.
            balances = {key: value for key, value in balances.items() if key in closure_scope}
        pending = account["pending_action"]
        if pending in ("security", "lookup"):
            return deny("pending", "Resolve the outstanding hold before changing or closing the account.", pending)
        total = account["given_cents"] + account["reserved_cents"]
        invoices = account["invoices"]
        if tool in MONEY:
            key = args["invoice_id"]
            invoice = invoices.get(key)
            if not invoice or not invoice["paid"]:
                raise RailError("expected an existing, paid invoice")
            amount = _payment(args)
            age, owed = balances[key]
            facts.update(age_days=age, disputed=invoice["disputed"], requested_cents=amount,
                         outstanding_cents=owed, proposed_total_cents=total + amount, full_total_cents=total + owed)
            if blocked("dispute"):
                return deny("dispute", "Do not give money on a disputed invoice.", "disputes")
            if blocked("whole-remedy"):
                return deny("whole-remedy", "The full remedy exceeds the cap. No partial payment.", "billing-lead")
            if blocked("overcharge"):
                return deny("overcharge", "Payment exceeds the remaining overcharge.", "get_invoice")
            if total + amount > cap:
                return deny("budget", "The call exceeds the remaining conversation budget.", "billing-lead")
            if blocked("refund-window"):
                return deny("refund-window", "The invoice is too old for cash.", "issue_credit")
            if blocked("cash-first"):
                return deny("cash-first", "The overcharge must be returned in cash.", "refund_invoice")
        elif tool == "change_plan":
            prices = account["prices_cents"]
            if args["plan"] not in prices or args["when"] not in ("now", "period_end"):
                raise RailError("unknown plan or effective date")
            facts.update(new_price_cents=prices[args["plan"]], current_price_cents=prices[account["plan"]],
                         period_end=args["when"] == "period_end")
            if blocked("downgrade"):
                return deny("downgrade", "Schedule a downgrade at period end.", "period_end")
        elif tool == "cancel_subscription":
            if args["when"] not in ("now", "period_end"):
                raise RailError("unknown cancellation date")
            facts["period_end"] = args["when"] == "period_end"
            if blocked("cancellation"):
                return deny("cancellation", "Schedule cancellation at period end.", "period_end")
        elif tool in CLOSE:
            reason = _closure_reason(account, tool, args, balances, window, cap)
            facts["closure_blocked"] = bool(reason)
            if blocked(CLOSURE):
                return deny(CLOSURE, *(reason or ("Closure condition matched.", "get_account")))
        return Decision(True, "pass", "All applicable compiled preconditions passed.")
    except RailError as err:
        return deny("invalid-input", str(err))


def _closure_reason(account, tool, args, balances, window, cap):
    if account["reserved_cents"]:
        return "Wait for payments in flight.", "lookup"
    if account["pending_action"] != "none":
        return "An account change is still pending.", account["pending_action"]
    if tool == "close_no_action" and (account["changed"] or account["given_cents"]):
        return "A change already occurred.", "get_account"
    if any(account["invoices"][key]["disputed"] for key in balances):
        return "A dispute requires escalation.", "disputes"
    ages = []
    for key, (age, owed) in balances.items():
        if account["invoices"][key]["paid"]:
            ages.append(age)
        if owed:
            route = "refund_invoice" if age <= window else "issue_credit"
            if account["given_cents"] + owed > cap:
                route = "billing-lead"
            return "A billing remedy is outstanding.", route
    if args.get("reason_code") == "outside_refund_window" and (not ages or min(ages) <= window):
        return "The account does not support this reason.", "list_invoices"
    if args.get("reason_code") == "customer_withdrew" and not account["customer_withdrew"]:
        return "The customer has not withdrawn the request.", "get_account"
    return None


class BillingRails:
    """Load only a complete artifact whose digest matches a separately reviewed, trusted value."""

    def __init__(self, text: str, *, approved_digest: str):
        pack = parse_json(text)
        if not isinstance(pack, dict) or digest(pack) != approved_digest or pack.get("format") != FORMAT:
            raise RailError("unknown or unapproved rail artifact")
        validate_program(pack)
        if (type(pack.get("window_days")) is not int or not 0 <= pack["window_days"] <= 9999
                or type(pack.get("cap_cents")) is not int or not 2 <= pack["cap_cents"] <= 9999999999):
            raise RailError("incomplete billing rails")
        bound = bind_tools([{"name": name, "inputSchema": schema} for name, schema in pack["tools"].items()])
        if bound != pack["tools"] or bind_state(pack.get("state")) != pack["state"]:
            raise RailError("invalid compiled contracts")
        self._pack = pack

    def decide(self, state: dict, tool: str, arguments: dict, *, closure_scope: set[str] | None = None) -> Decision:
        """A pass covers only the selected preconditions. Authorization and atomic settlement stay upstream."""
        return _evaluate(self._pack, state, tool, arguments, closure_scope=closure_scope)


def configure(sub):
    parser = sub.add_parser("check-rails", help="check a billing request against independently approved JSON rails")
    parser.add_argument("artifact", type=Path, help="reviewed billing rules and schemas")
    parser.add_argument("request", type=Path, help="JSON object with state, tool and arguments")
    parser.add_argument("--approved-sha256", required=True, help="trusted SHA-256 of the canonical rule artifact")


def command(args):
    """Check one proposed call offline. Request data cannot set approval or limit the closure scope."""
    try:
        rails = BillingRails(read_text(args.artifact), approved_digest=args.approved_sha256)
        request = parse_json(read_text(args.request))
        if not isinstance(request, dict) or set(request) != {"state", "tool", "arguments"}:
            raise RailError("expected exactly state, tool and arguments")
        decision = rails.decide(request["state"], request["tool"], request["arguments"])
    except RailError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(decision), sort_keys=True))
    return int(not decision.allowed)
