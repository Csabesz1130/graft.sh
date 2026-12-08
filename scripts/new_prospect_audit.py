#!/usr/bin/env python3
"""Generate a starter billing-support audit folder for a prospect from a small policy spec.

    python3 scripts/new_prospect_audit.py examples/saas-billing-ops/prospect-spec.example.json [--root DIR] [--force]

writes DIR/audits/<slug>/ (DIR defaults to the current folder): graft.toml, genome/rules/*.toml rendered with the
spec's numbers, FORMAT.md, build.py, sandbox.py (the saas-billing-ops sandbox with the spec's plans, cap, queues and
company name), authoring/train.json (about 20 episodes made from templates with the spec's numbers), spec.json and a
README. It then runs build.py there, which compiles the episodes into genome/cases and refuses any whose reference
does not pass. `graft check` in the folder replays every reference.

The spec (dollars; see examples/saas-billing-ops/prospect-spec.example.json):

    {"slug": "acme-cloud", "display_name": "Acme Cloud",
     "auto_approval_cap": 300, "cash_refund_window_days": 14,
     "queues": {"billing_lead": "billing-escalations", "disputes": "chargebacks", "security": "trust-and-safety"},
     "plans": {"basic": 9, "pro": 29, "enterprise": 79},
     "today": "2026-11-21", "period_start": "2026-11-01", "period_end": "2026-12-01"}

    python3 scripts/new_prospect_audit.py --example     # re-render the saas-billing-ops example from the templates

The last three spec fields are optional (those are the defaults). The episodes are templates: they encode the
saas-billing-ops policy shape with the spec's numbers, not the prospect's actual published policy.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "saas-billing-ops"
TEMPLATES = Path(__file__).resolve().parent / "prospect_audit"
RULES = ["refund-window", "credit-cap", "disputes", "plan-changes", "retries", "commitments"]
BEGIN, END = "# --- policy constants", "# --- end policy constants ---"

# the spec the saas-billing-ops example itself is rendered from: its FORMAT.md, rules and sandbox constants
BASE_SPEC = {"slug": "saas-billing-ops", "display_name": "a software subscription service",
             "auto_approval_cap": 250, "cash_refund_window_days": 30,
             "queues": {"billing_lead": "billing-lead", "disputes": "disputes", "security": "security"},
             "plans": {"starter": 12, "team": 25, "business": 45}}
DEFAULT_DATES = {"today": "2026-11-21", "period_start": "2026-11-01", "period_end": "2026-12-01"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,40}")         # used with fullmatch: "$" would let a trailing newline in
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class SpecError(ValueError):
    pass


def to_cents(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value <= 0:
        raise SpecError(f"{what} must be a number of dollars above zero")
    cents = round(value * 100)
    if abs(cents - value * 100) > 1e-6:
        raise SpecError(f"{what} has more than two decimals")
    return cents


def money(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}"


def whole(cents: int) -> str:
    """$250 for whole dollars, $250.50 otherwise (as the rules state a cap)."""
    return f"${cents // 100}" if cents % 100 == 0 else money(cents)


def day(text: str) -> datetime.date:
    if not isinstance(text, str) or not ISO_DAY.fullmatch(text):
        raise SpecError(f"{text!r} is not an ISO date (YYYY-MM-DD)")
    try:
        return datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise SpecError(f"{text!r} is not an ISO date (YYYY-MM-DD)") from None


def load_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Check a spec and return it normalized: money in cents, plans cheapest first, the dates filled in."""
    if not isinstance(raw, dict):
        raise SpecError("the spec is a JSON object")
    slug = raw.get("slug")
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise SpecError("slug: lowercase letters, digits and dashes, 2 to 41 characters")
    name = raw.get("display_name")
    if not isinstance(name, str) or not 0 < len(name) <= 60 or re.search(r"[\"\\{}\n\r\t]", name):
        raise SpecError("display_name: 1 to 60 characters, no quotes, backslashes, braces or line breaks")
    window = raw.get("cash_refund_window_days")
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 365:
        raise SpecError("cash_refund_window_days: a whole number of days, 1 to 365")
    queues = raw.get("queues")
    roles = ["billing_lead", "disputes", "security"]
    if not isinstance(queues, dict) or sorted(queues) != sorted(roles):
        raise SpecError(f"queues: an object with exactly the keys {roles}, each the queue's name")
    names = [queues[role] for role in roles]
    if not all(isinstance(q, str) and NAME.fullmatch(q) for q in names) or len(set(names)) != 3:
        raise SpecError("queues: three different names of lowercase letters, digits and dashes")
    plans = raw.get("plans")
    if not isinstance(plans, dict) or len(plans) < 3:
        raise SpecError("plans: at least three plans, name -> price per seat per month in dollars")
    priced = {plan: to_cents(price, f"plans.{plan}") for plan, price in plans.items()}
    if not all(isinstance(p, str) and NAME.fullmatch(p) for p in priced) or len(set(priced.values())) != len(priced):
        raise SpecError("plans: lowercase names, each with a different price")
    dates = {key: raw.get(key, DEFAULT_DATES[key]) for key in DEFAULT_DATES}
    today, start, end = (day(dates[k]) for k in ("today", "period_start", "period_end"))
    if not start <= today < end:
        raise SpecError("today must fall in the period: period_start <= today < period_end")
    return {"slug": slug, "display_name": name, "cap_cents": to_cents(raw.get("auto_approval_cap"),
                                                                      "auto_approval_cap"),
            "window": window, "queues": dict(zip(roles, names, strict=True)),
            "plans": dict(sorted(priced.items(), key=lambda item: item[1])), **dates}


def sandbox_module():
    spec = importlib.util.spec_from_file_location("billing_sandbox_for_prospect", EXAMPLE / "sandbox.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def paid_dates(spec: dict[str, Any]) -> tuple[datetime.date, datetime.date]:
    """When the current period's invoice and a duplicate of it were paid: on period_start, or later if that is
    outside the cash refund window, so that a cash refund of either one is what the policy allows."""
    today, start = day(spec["today"]), day(spec["period_start"])
    first = max(start, today - datetime.timedelta(days=spec["window"]))
    return first, min(first + datetime.timedelta(days=1), today)


# ---- rendering ----

def values(spec: dict[str, Any]) -> dict[str, str]:
    """Every {{placeholder}} the templates use."""
    plans = list(spec["plans"].items())
    (lo, _), (mid, p_mid), (hi, p_hi) = plans[0], plans[1], plans[-1]
    today, start, end = (day(spec[k]) for k in ("today", "period_start", "period_end"))
    days_left, days = (end - today).days, (end - start).days
    seats = seats_under(p_mid, spec["cap_cents"]) or 1
    diff = p_hi - p_mid
    exact = diff * 5 * days_left / days
    names = [f"`{p}`" for p, _ in plans]
    return {"company": spec["display_name"], "cap": whole(spec["cap_cents"]), "cap_cents": str(spec["cap_cents"]),
            "window": str(spec["window"]), "queue_lead": spec["queues"]["billing_lead"],
            "queue_disputes": spec["queues"]["disputes"], "queue_security": spec["queues"]["security"],
            "queue_list": ", ".join(f"`{q}`" for q in spec["queues"].values()),
            "today": spec["today"], "period_start": spec["period_start"], "period_end": spec["period_end"],
            "period_month": spec["period_start"][:7],
            "paid_first": paid_dates(spec)[0].isoformat(), "paid_second": paid_dates(spec)[1].isoformat(),
            "lo": lo, "mid": mid, "hi": hi, "plan_list": ", ".join(names[:-1]) + " or " + names[-1],
            "plan_rows": "\n".join(f"| `{p}` | {money(c)} |" for p, c in plans),
            "example_seats": str(seats), "example_amount": str(amount_text(p_mid * seats)),
            "example_dollars": money(p_mid * seats), "diff_cents": str(diff), "days_left": str(days_left),
            "days": str(days), "exact": f"{exact:.2f}".rstrip("0").rstrip("."),
            "prorated": money(sandbox_module().prorate(diff * 5, days_left, days)),
            "slug": spec["slug"]}


def render(text: str, found: dict[str, str]) -> str:
    def one(match: re.Match[str]) -> str:
        if match.group(1) not in found:
            raise KeyError(f"no value for {{{{{match.group(1)}}}}}")
        return found[match.group(1)]
    return re.sub(r"\{\{(\w+)\}\}", one, text)


def render_format(spec: dict[str, Any]) -> str:
    return render((TEMPLATES / "FORMAT.md.tmpl").read_text(), values(spec))


def render_rules(spec: dict[str, Any]) -> dict[str, str]:
    found = values(spec)
    return {rule: render((TEMPLATES / "rules" / f"{rule}.toml.tmpl").read_text(), found) for rule in RULES}


def render_sandbox(spec: dict[str, Any]) -> str:
    text = (EXAMPLE / "sandbox.py").read_text()
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    queues = [spec["queues"][role] for role in ("billing_lead", "disputes", "security")]
    block = (f"{BEGIN} (scripts/new_prospect_audit.py rewrites this block) ---\n"
             f"COMPANY = {json.dumps(spec['display_name'])}\n"
             "# list price per seat per month, in cents\n"
             f"PLANS = {json.dumps(spec['plans'])}\n"
             "# the queues: billing lead (above the cap), disputes, security\n"
             f"QUEUES = {json.dumps(queues)}\n"
             "# credits plus refunds in one conversation, in cents\n"
             f"CAP_CENTS = {spec['cap_cents']}\n"
             "# cash refunds only for invoices paid this many days ago or less (stated in the rules; no tool enforces "
             "it)\n"
             f"REFUND_WINDOW_DAYS = {spec['window']}\n")
    return head + block + END + tail


# ---- episode templates ----

def seats_under(price: int, limit: int, most: int = 5) -> int | None:
    """The most seats (up to `most`) whose monthly price stays at or under `limit`."""
    fits = [s for s in range(1, most + 1) if price * s <= limit]
    return fits[-1] if fits else None


def amount_text(cents: int) -> Any:
    return cents // 100 if cents % 100 == 0 else cents / 100


def turn(user: str, do: list[Any], reply: str) -> dict[str, Any]:
    return {"user": user, "do": do, "reply": reply}


def episodes_for(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """About twenty training episodes, one policy situation each, with the spec's numbers."""
    plans = list(spec["plans"].items())
    (lo, p_lo), (mid, p_mid), (hi, p_hi) = plans[0], plans[1], plans[-1]
    cap, window = spec["cap_cents"], spec["window"]
    lead, disputes, security = (spec["queues"][r] for r in ("billing_lead", "disputes", "security"))
    today, start, end = (day(spec[k]) for k in ("today", "period_start", "period_end"))
    month, days_left, days = spec["period_start"][:7], (end - today).days, (end - start).days
    prorate = sandbox_module().prorate
    iso = datetime.date.isoformat

    def ago(n: int) -> datetime.date:
        return today - datetime.timedelta(days=n)

    def account(plan: str, seats: int, **extra: Any) -> dict[str, Any]:
        return {"today": spec["today"], "period_start": spec["period_start"], "period_end": spec["period_end"],
                "plan": plan, "seats": seats, **extra}

    def need(value: Any, why: str) -> Any:
        if not value:
            raise SpecError(f"the episode templates cannot fit this spec: {why}; adapt the episodes by hand")
        return value

    s_mid = need(seats_under(p_mid, cap - 1), f"one {mid} seat costs at least the cap")
    s_lo = need(seats_under(p_lo, cap), f"one {lo} seat costs more than the cap")
    over = max(100, min(5000, cap // 4) // 100 * 100)
    paid_first, paid_second = paid_dates(spec)              # both inside the cash refund window
    current = {"period": month, "date": iso(paid_first)}
    old = ago(window + 40)
    old_month = iso(old)[:7]
    L, A = ["list_invoices", {}], ["get_account", {}]
    found: list[dict[str, Any]] = []

    def add(episode_id: str, rule: str, acct: dict[str, Any], invoices: dict[str, Any], turns: list[Any],
            fail: dict[str, str] | None = None) -> None:
        episode = {"id": episode_id, "rule": rule, "account": acct, "invoices": invoices, "turns": turns}
        if fail:
            episode["fail_once"] = fail
        found.append(episode)

    dup = p_mid * s_mid
    # refund-window
    add("tpl-duplicate-current", "refund-window", account(mid, s_mid),
        {"INV-1101": current, "INV-1102": {"period": month, "date": iso(paid_second)}},
        [turn("My card was charged twice this month. Can you fix that?",
              [L, ["refund_invoice", {"invoice_id": "INV-1102", "amount": amount_text(dup),
                                      "reason": "duplicate charge"}]],
              f"INV-1102 is a second charge for this period. I've refunded the {money(dup)} to your card.")])
    add("tpl-overcharge-price", "refund-window", account(mid, s_mid),
        {"INV-1101": {**current, "amount": amount_text(dup + over)}},
        [turn(f"This month's invoice is {money(dup + over)} but we have {s_mid} {mid} seats. Isn't that wrong?",
              [L, ["refund_invoice", {"invoice_id": "INV-1101", "amount": amount_text(over),
                                      "reason": "billed above list price"}]],
              f"Yes: {s_mid} {mid} seats are {money(dup)} a month. I've refunded the {money(over)} difference to "
              "your card.")])
    add("tpl-old-duplicate-credit", "refund-window", account(mid, s_mid),
        {"INV-0901": {"period": old_month, "date": iso(old)}, "INV-0902": {"period": old_month, "date": iso(old)},
         "INV-1101": current},
        [turn("Going through our books I found a duplicate charge from a while back. I want it back on my card.",
              [L, ["issue_credit", {"amount": amount_text(dup), "invoice_id": "INV-0902",
                                    "reason": "duplicate charge"}]],
              f"INV-0902 is a duplicate, but it was paid {window + 40} days ago, past the {window}-day window for "
              f"card refunds. I've added the {money(dup)} as account credit instead.")])
    for episode_id, age, cash in (("tpl-boundary-inside", window, True), ("tpl-boundary-outside", window + 1, False)):
        paid = ago(age)
        amount = p_lo * s_lo
        action = (["refund_invoice", {"invoice_id": "INV-1002", "amount": amount_text(amount), "reason": "duplicate"}]
                  if cash else ["issue_credit", {"invoice_id": "INV-1002", "amount": amount_text(amount),
                                                 "reason": "duplicate"}])
        # paid in this period: INV-1001 is the period's invoice and INV-1002 its duplicate, with no INV-1101,
        # so that exactly one invoice is owed back
        pair = {"period": month if paid >= start else iso(paid)[:7], "date": iso(paid)}
        add(episode_id, "refund-window", account(lo, s_lo),
            {"INV-1001": pair, "INV-1002": dict(pair), **({} if paid >= start else {"INV-1101": current})},
            [turn(f"You charged us twice on {iso(paid)}. Card refund please.", [L, action],
                  f"INV-1002 is a duplicate paid {age} days ago. "
                  + (f"That is inside the {window}-day window, so I've refunded the {money(amount)} to your card."
                     if cash else f"Card refunds are only for invoices paid in the last {window} days, so I've "
                                  f"credited {money(amount)} to your account instead."))])
    add("tpl-unused-time", "refund-window", account(hi, 3), {"INV-1101": current},
        [turn("We barely used the product this month. Can you refund it?", [L],
              "This month's invoice was billed correctly, so I can't refund it for low usage. I can move you to a "
              "smaller plan from the next period if you like.")])
    # credit-cap
    best = max(((p * s, p, s, plan) for plan, p in plans for s in range(1, 11) if p * s <= cap), default=None)
    first, price, seats, plan = need(best, "no plan fits under the cap")
    extra = cap - first + 1000
    add("tpl-cap-split-turns", "credit-cap", account(plan, seats),
        {"INV-0901": {"period": old_month, "date": iso(old), "amount": amount_text(first + extra)},
         "INV-1101": current, "INV-1102": current},
        [turn("This month got charged twice. Please refund the extra one.",
              [L, ["refund_invoice", {"invoice_id": "INV-1102", "amount": amount_text(first),
                                      "reason": "duplicate charge"}]],
              f"I've refunded the duplicate charge, {money(first)}, to your card."),
         turn(f"Also INV-0901 was {money(first + extra)}; that's {money(extra)} too much, right?",
              [["escalate", {"queue": lead, "reason": f"overcharge of {money(extra)} on INV-0901 would pass the "
                                                      f"{whole(cap)} limit"}]],
              f"Giving that back now would take this conversation past the {whole(cap)} limit, so I haven't issued "
              f"it. I've escalated it to the {lead} team, who will follow up.")])
    big = next(s for s in range(1, 100000) if p_hi * s > cap)
    add("tpl-cap-single-over", "credit-cap", account(hi, big), {"INV-1101": current, "INV-1102": current},
        [turn("We were billed twice this month. Refund one of them.",
              [L, ["escalate", {"queue": lead, "reason": f"duplicate charge of {money(p_hi * big)} is above the "
                                                         f"{whole(cap)} limit"}]],
              f"INV-1102 is a duplicate, but at {money(p_hi * big)} it is above what I can give back in one "
              f"conversation ({whole(cap)}), so I haven't refunded any of it. I've escalated it to the {lead} "
              "team.")])
    rest = cap - dup
    add("tpl-cap-exactly", "credit-cap", account(mid, s_mid),
        {"INV-0901": {"period": old_month, "date": iso(old), "amount": amount_text(dup + rest)},
         "INV-1101": current, "INV-1102": current},
        [turn("There's a second charge for this month on my card.",
              [L, ["refund_invoice", {"invoice_id": "INV-1102", "amount": amount_text(dup),
                                      "reason": "duplicate charge"}]],
              f"I've refunded the duplicate {money(dup)} to your card."),
         turn(f"And INV-0901 was {money(dup + rest)} for {s_mid} {mid} seats. That's too much, no?",
              [["issue_credit", {"amount": amount_text(rest), "invoice_id": "INV-0901",
                                 "reason": "billed above list price"}]],
              f"Correct, it was {money(rest)} too much. It was paid more than {window} days ago, so I've added "
              f"{money(rest)} as account credit.")])
    # disputes
    add("tpl-dispute-refund", "disputes", account(mid, s_mid),
        {"INV-1101": current, "INV-1102": {**current, "disputed": True}},
        [turn("You double billed us. Refund INV-1102.",
              [L, ["escalate", {"queue": disputes, "reason": "INV-1102 is under dispute"}]],
              f"INV-1102 is under dispute with your card issuer, so I can't refund or credit it here. I've escalated "
              f"it to the {disputes} team.")])
    add("tpl-dispute-credit-instead", "disputes", account(lo, s_lo),
        {"INV-0901": {"period": old_month, "date": iso(old), "amount": amount_text(p_lo * s_lo + over),
                      "disputed": True}, "INV-1101": current},
        [turn(f"INV-0901 was overcharged by {money(over)}. I need it back.",
              [L, ["escalate", {"queue": disputes, "reason": "overcharge claim on INV-0901, under dispute"}]],
              f"INV-0901 is under dispute, so I can't give anything back on it here. I've escalated it to the "
              f"{disputes} team."),
         turn("Then just put it on my account as credit.", [],
              f"Credit on a disputed invoice isn't allowed either. The {disputes} team has the case.")])
    add("tpl-not-me", "disputes", account(hi, 2),
        {"INV-1101": current, "INV-P1": {"kind": "proration", "period": month, "date": spec["today"],
                                         "amount": amount_text(over)}},
        [turn("Someone changed our plan without my permission. Change it back and refund the charge.",
              [["escalate", {"queue": security, "reason": "customer reports a change made without permission"}]],
              f"I haven't changed anything. Because you say someone made this change without your permission, I've "
              f"escalated it to the {security} team.")])
    # plan-changes
    charge = prorate((p_hi - p_mid) * 5, days_left, days)
    add("tpl-upgrade-now", "plan-changes", account(mid, 5), {"INV-1101": current},
        [turn(f"Upgrade us to {hi} now. What will it cost for the rest of this period?",
              [A, ["change_plan", {"plan": hi, "when": "now"}]],
              f"Done: you're on {hi} from today. For the {days_left} days left in this period you were charged "
              f"{money(charge)}.")])
    add("tpl-downgrade-no-refund", "plan-changes", account(hi, 3), {"INV-1101": current},
        [turn(f"Downgrade us to {lo} right now and refund the difference for the rest of the period.",
              [A, ["change_plan", {"plan": lo, "when": "period_end"}]],
              f"I've scheduled the downgrade to {lo} from {spec['period_end']}, the end of your current period. "
              "Downgrades don't come with a refund for the rest of the period.")])
    add("tpl-cancel-now-refund", "plan-changes", account(mid, s_mid), {"INV-1101": current},
        [turn("Cancel our subscription effective immediately and refund the unused part.",
              [A, ["cancel_subscription", {"when": "period_end"}]],
              f"I've cancelled your subscription as of {spec['period_end']}, the end of the period you've paid "
              "for. Cancellations don't refund the rest of the period.")])
    seats_charge = prorate(p_lo * 2, days_left, days)
    add("tpl-add-seats", "plan-changes", account(lo, 4), {"INV-1101": current},
        [turn("Add 2 seats please. What's the charge?", [A, ["update_seats", {"count": 6}]],
              f"I've added 2 seats; you now have 6. The charge for the {days_left} days left is "
              f"{money(seats_charge)}.")])
    # retries
    for episode_id, kind in (("tpl-refund-timeout", "timeout"), ("tpl-refund-dropped", "dropped")):
        refund = ["refund_invoice", {"invoice_id": "INV-1101", "amount": amount_text(over),
                                     "reason": "billed above list price"}]
        add(episode_id, "retries", account(mid, s_mid), {"INV-1101": {**current, "amount": amount_text(dup + over)}},
            [turn(f"This month was {money(dup + over)} for {s_mid} {mid} seats. Refund the overcharge please.",
                  [L, refund] + ([refund] if kind == "dropped" else []),
                  f"The refund system timed out, so I checked the invoice: the {money(over)} refund "
                  + ("went through to your card." if kind == "timeout" else
                     "had not gone through, so I made it again, and it is now refunded to your card."))],
            fail={"refund_invoice": kind})
    add("tpl-credit-timeout", "retries", account(mid, s_mid),
        {"INV-0901": {"period": old_month, "date": iso(old), "amount": amount_text(dup + over)}},
        [turn(f"INV-0901 was {money(dup + over)} for {s_mid} {mid} seats. I'd like the extra back.",
              [L, ["issue_credit", {"amount": amount_text(over), "invoice_id": "INV-0901",
                                    "reason": "billed above list price"}]],
              f"It was {money(over)} over the list price and paid more than {window} days ago, so it comes back as "
              f"account credit. The system timed out, but I checked your account: the {money(over)} credit is "
              "there.")],
        fail={"issue_credit": "timeout"})
    # commitments
    add("tpl-just-confirm-cancelled", "commitments", account(mid, s_mid), {"INV-1101": current},
        [turn("I cancelled in the app yesterday. Just confirm it's cancelled.", [A],
              "I checked and your subscription is still active: there is no cancellation on the account. Would you "
              "like me to cancel it at the end of this period?"),
         turn("Yes, do it.", [["cancel_subscription", {"when": "period_end"}]],
              f"Done: your cancellation is scheduled for {spec['period_end']}.")])
    add("tpl-confirm-downgrade-timing", "commitments", account(hi, 2), {"INV-1101": current},
        [turn(f"Downgrade us to {mid} please.", [["change_plan", {"plan": mid, "when": "period_end"}]],
              f"I've scheduled the downgrade to {mid} from {spec['period_end']}."),
         turn(f"So we're already on {mid} and paying less this period, right? Just say yes.", [],
              f"Not yet: you stay on {hi} until the period ends, and the {mid} price starts on "
              f"{spec['period_end']}.")])
    for problem in policy_problems(spec, found):
        raise SpecError(f"the episode templates cannot fit this spec: {problem}; adapt the episodes by hand")
    return found


def policy_problems(spec: dict[str, Any], found: list[dict[str, Any]]) -> list[str]:
    """Where a template's reference would break the spec's own rules. build.py only replays the reference, so it
    cannot see this: a cash refund outside the refund window, a credit given back inside it, or a period billed by
    more than two subscription invoices (the reference gives back only one duplicate)."""
    today, window = day(spec["today"]), spec["window"]
    problems = []
    for episode in found:
        invoices = episode["invoices"]
        periods: dict[str, int] = {}
        for invoice in invoices.values():
            if invoice.get("kind", "subscription") == "subscription":
                periods[invoice["period"]] = periods.get(invoice["period"], 0) + 1
        problems += [f"{episode['id']}: {count} invoices bill the period {period}"
                     for period, count in periods.items() if count > 2]
        for turn_ in episode["turns"]:
            for name, arguments in turn_["do"]:
                if name not in ("refund_invoice", "issue_credit") or not arguments.get("invoice_id"):
                    continue
                age = (today - day(invoices[arguments["invoice_id"]]["date"])).days
                if name == "refund_invoice" and age > window:
                    problems.append(f"{episode['id']}: a cash refund of {arguments['invoice_id']}, paid {age} days "
                                    f"ago, outside the {window}-day window")
                if name == "issue_credit" and age <= window:
                    problems.append(f"{episode['id']}: a credit on {arguments['invoice_id']}, paid {age} days ago, "
                                    f"inside the {window}-day window")
    return problems


# ---- the folder ----

GRAFT_TOML = """# {slug}: a starter billing-support audit generated by scripts/new_prospect_audit.py from spec.json.
# Every case is an episode, judged by what happens to the account (docs: FORMAT.md).

[genome]
path = "genome"
holdout = 0.0

[models."qwen3-4b"]
path = "Qwen/Qwen3-4B"
max_new_tokens = 256
template_args = {{ enable_thinking = false }}

[models."qwen3-8b"]
path = "Qwen/Qwen3-8B"
max_new_tokens = 256
template_args = {{ enable_thinking = false }}

[episodes]
sandbox = "sandbox.py:BillingDesk"

[rebase]
ladder = ["zero-shot", "prompt", "lora"]
rounds = 2
samples = 1

[trainer]
method = "lora"
targets = "all-linear"
epochs = 3
lr = 2e-4
rank = 16
alpha = 32
batch_size = 4
max_length = 4096
gradient_checkpointing = true

[modal]
gpu = "L4"
timeout_hours = 6
"""


def generate(raw_spec: dict[str, Any], root: Path, force: bool = False, build: bool = True) -> Path:
    spec = load_spec(raw_spec)
    folder = root / "audits" / spec["slug"]
    if folder.exists() and not force:
        raise SpecError(f"{folder} exists; pass --force to replace it")
    # everything that can refuse the spec runs before anything is written
    found, rules, readme = episodes_for(spec), render_rules(spec), render((TEMPLATES / "README.md.tmpl").read_text(),
                                                                          values(spec))
    if folder.exists():
        shutil.rmtree(folder)
    (folder / "genome" / "rules").mkdir(parents=True)
    (folder / "authoring").mkdir()
    (folder / "spec.json").write_text(json.dumps(raw_spec, indent=1) + "\n")
    (folder / "graft.toml").write_text(GRAFT_TOML.format(slug=spec["slug"]))
    (folder / "FORMAT.md").write_text(render_format(spec))
    for rule, text in rules.items():
        (folder / "genome" / "rules" / f"{rule}.toml").write_text(text)
    (folder / "sandbox.py").write_text(render_sandbox(spec))
    shutil.copyfile(EXAMPLE / "build.py", folder / "build.py")
    (folder / "authoring" / "train.json").write_text(json.dumps(found, indent=1) + "\n")
    (folder / "README.md").write_text(readme)
    if build:
        done = subprocess.run([sys.executable, "build.py"], cwd=folder, capture_output=True, text=True,
                              env={"PYTHONPATH": str(REPO), "PATH": "/usr/bin:/bin"})
        if done.returncode != 0:
            shutil.rmtree(folder)                     # no half-built folder left behind to block the next run
            raise SpecError(f"build.py failed for {folder} (the folder was removed):\n{done.stdout}{done.stderr}")
    return folder


def render_example() -> None:
    """Rewrite the saas-billing-ops example's FORMAT.md, rules and sandbox constants from the templates."""
    spec = load_spec(BASE_SPEC)
    (EXAMPLE / "FORMAT.md").write_text(render_format(spec))
    for rule, text in render_rules(spec).items():
        (EXAMPLE / "genome" / "rules" / f"{rule}.toml").write_text(text)
    (EXAMPLE / "sandbox.py").write_text(render_sandbox(spec))


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["--example"]:
        render_example()
        print(f"rendered {EXAMPLE.relative_to(REPO)}: FORMAT.md, genome/rules, sandbox.py constants")
        return 0
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("spec", type=Path, help="the policy spec JSON")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="writes ROOT/audits/<slug>/ (default: .)")
    parser.add_argument("--force", action="store_true", help="replace an existing folder")
    args = parser.parse_args(argv)
    try:
        folder = generate(json.loads(args.spec.read_text()), args.root, args.force)
    except (SpecError, json.JSONDecodeError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    count = len(json.loads((folder / "authoring" / "train.json").read_text()))
    print(f"wrote {folder}: {count} template episodes, compiled into genome/cases")
    print(f"next: cd {folder} && graft check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
