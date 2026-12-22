"""Put one Python function that moves money or changes an account behind the gateway, in one process.

    from pathlib import Path
    from graft.protect import protect

    HERE = Path(__file__).resolve().parent

    @protect(policy=HERE / "policy.json", ledger=HERE / "refunds.sqlite", key="order_id",
             amount="amount_cents", account=customer_of, case=look_up_order)
    def refund_order(order_id: str, amount_cents: int, idempotency_key: str = "") -> dict:
        reply = provider.refund(order_id, amount_cents, idempotency_key=idempotency_key)
        return {"outcome": "confirmed", "reference": reply.id, "amount": reply.amount}

The result keeps the function's name, signature and docstring, so an agent framework can register it as a tool.
Every check is the gateway's own: policy, account limits, reservation, dispatch record and reconciliation. This
module supplies the credentials, the order record and the business key that a service would otherwise supply.

What it does not protect against:

- An agent that can reach the provider another way, for example with the provider's API key and a shell, or a
  second tool that is not wrapped. Only calls through the returned function are checked.
- A lookup, a `case` function or a provider reply that is wrong. graft records what they say and believes them.
- Code in the same process. That process holds both the caller's and the policy owner's keys, so separation of
  duties is a convention here. Anything that can import your module can also open the ledger file. Run a
  `graft.gateway.Gateway` in its own service when the agent's code is not trusted.
- A lost or restored ledger. Business keys are remembered there and nowhere else.
"""

from __future__ import annotations

import copy
import functools
import inspect
import json
import logging
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path

from graft import signing
from graft.gateway import Gateway, UnknownOutcome, validate_ack
from graft.guard import canonical, digest
from graft.identity import Authority, Authorization, PolicyGrant, Principal, sign_request
from graft.ledger import HELD, IN_FLIGHT_SECONDS, Conflict, Ledger, identifier, integer
from graft.policy import compile_policy, read_policy

TENANT, OWNER, SERVICE = "protected-tool", "policy-owner", "graft-protect"
IDEMPOTENCY = "idempotency_key"
OPEN = "reconcile_before_retry"
LATE = "confirmed_after_failed"
SEND_SECONDS = 30      # a process stopped for longer between its record and the send no longer sends
log = logging.getLogger(__name__)


def protect(fn=None, /, *, policy, ledger, key, account, amount=None, case=None, ignore=(), keys=None,
            resend_within=None):
    """Return `fn` with every call checked, recorded and never sent again while its outcome is unknown.

    policy   path of a graft-policy/1 file with a rule named after the function. To change it later, raise its
             version and restart the workers. What an account already used still counts
    ledger   path of the SQLite ledger, created with owner-only permissions. Share it between workers on one host.
             Use an absolute path: a relative one in another working directory is a new, empty ledger
    key      names the thing that may happen once, such as the order. Never a request ID, a ticket or a time
    amount   whole number in the policy's unit. Leave it out for a policy in `count`, such as one for bookings or
             orders: every action then counts as one, and the reply needs no amount
    account  whose cumulative limit the amount counts against. Look it up rather than let the agent choose it
    case     looks up the trusted facts, given the arguments. Required when the rule checks any: returns a dict
             with the fields the rule needs from facts, state, created and owed. Never fill it from model text
    ignore   arguments that do not change the action, such as a request ID or a free-text reason
    keys     directory for two Ed25519 keys, created with owner-only permissions. Outcomes are then signed and
             `export()` writes them for `graft verify-chain`. Needs the `sign` extra
    resend_within  seconds for which the provider answers a repeated idempotency key with its first result and does
             not act again. An unresolved action is then sent again under the same key when it is asked for again,
             and only a confirmation settles it. Leave it out unless the provider documents this. The clocks of your
             hosts must be synchronized

    `key`, `amount` and `account` are the name of an argument, or a function of the arguments as a dict.

    `fn` returns {"outcome": "confirmed", "reference": ..., "amount": ...} or {"outcome": "declined",
    "reference": ...}. Return "declined" only when the provider says it did not and will not act. Anything else,
    an exception or a timeout leaves the outcome unknown. `fn` needs its own network timeout. If it has a
    parameter called `idempotency_key`, graft supplies the value and ignores one sent by the caller. In `**kwargs`
    graft replaces a value the caller sent, and adds none when there is none.

    The returned function answers with a dict of status, reason, key, transaction, reference and replay. Annotate
    `fn` with `-> dict`. It also has `unresolved()`, `reconcile(lookup)`, `conflicts()`, `allow_retry(key)` and
    `export(folder)` for the operator. Do not register those as tools.
    """
    if fn is None:
        return functools.partial(protect, policy=policy, ledger=ledger, key=key, amount=amount, account=account,
                                 case=case, ignore=ignore, keys=keys, resend_within=resend_within)
    tool = _Protected(fn, policy, ledger, {"key": key, "amount": amount, "account": account}, case, ignore, keys,
                      resend_within)

    @functools.wraps(fn)
    def protected(*args, **kwargs):
        return tool.call(args, kwargs)

    for name in ("unresolved", "reconcile", "conflicts", "allow_retry", "export"):
        setattr(protected, name, getattr(tool, name))
    return protected


def _signer(folder):
    from graft.evidence import Signer

    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _warn_if_shared(folder, 0o022)
    paths = [folder / "authorization.pem", folder / "execution.pem"]
    for path in paths:
        public = path.with_suffix(".pub")
        orphan = public.exists()    # read before the private key, because another worker creates that one first
        if path.exists():
            continue
        if orphan:
            raise signing.SigningError(f"{public} has no private key beside it. Restore {path.name} or move it away")
        with tempfile.TemporaryDirectory(dir=folder) as made:
            new = Path(made) / path.name
            signing.keygen(new)
            try:
                os.link(new, path)  # complete or absent, never replaced
            except FileExistsError:
                continue            # a worker started at the same moment was first, use its key
            os.link(new.with_suffix(".pub"), public)
    return Signer.load(*paths)


def _warn_if_shared(path, bits):
    if os.name == "posix" and (mode := path.stat().st_mode & 0o777) & bits:
        log.warning("%s is open to other users of this machine (mode %03o)", path, mode)


def _not_ordinary(fn):
    checks = (inspect.iscoroutinefunction, inspect.isgeneratorfunction, inspect.isasyncgenfunction)
    # An async function can hide under a decorator or in an object's __call__. It would return without running.
    layers = [layer for f in (fn, inspect.unwrap(fn)) for layer in (f, f.__call__)]
    return any(check(layer) for check in checks for layer in layers)


def _gateway_only(rule):
    return bool(rule.review or rule.requires or rule.taint_step_up)


def _load(path):
    try:
        return read_policy(Path(path))
    except ImportError as exc:
        from graft.extras import install_hint

        raise ImportError(f"a YAML policy needs PyYAML: {install_hint('policy')}") from exc


class _Protected:
    def __init__(self, fn, policy, ledger, sources, case, ignore, keys, resend_within):
        if _not_ordinary(fn):
            raise TypeError("protect() takes an ordinary function, not an async function or a generator. Write a "
                            "synchronous one, and call it from async code with asyncio.to_thread")
        self.fn, self.sources, self.case, self.ignore = fn, sources, case, frozenset(ignore)
        self.tool, self.signature = fn.__name__, inspect.signature(fn)
        self.counted = sources["amount"] is None
        document = _load(policy)
        self.policy = compile_policy(document)
        if self.counted:
            if self.policy.unit != "count":
                raise ValueError(f"the policy is in {self.policy.unit}, pass amount=. Only a count needs none")
            sources["amount"] = lambda args: 1
        self.rule = self.policy.rules.get(self.tool)
        if self.rule is None:
            raise ValueError(f"the policy has no rule named {self.tool}, it has {', '.join(self.policy.rules)}")
        if _gateway_only(self.rule):
            raise ValueError("review, requires and taint_step_up need graft.gateway, protect() cannot satisfy them")
        self.needs = {name for name, used in (
            ("facts", self.rule.facts), ("state", self.rule.prohibited),
            ("created", self.rule.max_age is not None), ("owed", self.rule.fulfills),
        ) if used}
        if self.needs and case is None:
            raise ValueError(f"the rule for {self.tool} checks {', '.join(sorted(self.needs))}, pass case=")
        params = self.signature.parameters
        if resend_within is not None and (
            type(resend_within) is not int or resend_within <= IN_FLIGHT_SECONDS or IDEMPOTENCY not in params
        ):
            raise ValueError(f"resend_within is a whole number of seconds above {IN_FLIGHT_SECONDS}, and {self.tool} "
                             f"needs an argument named {IDEMPOTENCY} that it passes to the provider")
        self.resend_within = resend_within
        self.extra = next((name for name, p in params.items() if p.kind is p.VAR_KEYWORD), None)
        named = {source for source in sources.values() if isinstance(source, str)}
        if missing := (named | self.ignore) - params.keys():
            if self.extra is None:
                raise ValueError(f"{self.tool} has no argument named {', '.join(sorted(missing))}")
        if hidden := named & (self.ignore | {IDEMPOTENCY}):
            raise ValueError(f"key, amount and account cannot come from the ignored {', '.join(sorted(hidden))}")
        self.secrets = {kid: secrets.token_bytes(32) for kid in ("intake", "caller", "operator")}
        signer = _signer(keys) if keys is not None else None
        self.mode = "enforce+receipt" if signer else "enforce"
        self.ledger = Ledger(ledger, signer=signer)
        if not self.ledger.db.postgres:
            _warn_if_shared(Path(self.ledger.db.target), 0o077)
        with self.ledger.atomic(TENANT) as (sql, _):
            self._activate(sql, document)

    def _versions(self, sql):
        """Every version of this policy the ledger has used, oldest first. The last one is active."""
        documents = self.ledger.fact(sql, TENANT, "policy-documents", self.policy.name, [])
        return [compile_policy(document) for document in documents]

    def _activate(self, sql, document):
        """Pin the policy of a new ledger, or replace the active version with a higher one.

        Exposure stays: limits count the transactions of an account, whichever version allowed them. Workers that
        still run the old version are refused before they send anything, and can record the reply to a request that
        is already on its way.
        """
        new, versions = self.policy, self._versions(sql)
        binding = [OWNER, new.version, new.sha256]
        pinned = self.ledger.fact(sql, TENANT, "policy", new.name)
        # Limits count per policy ID, so a renamed policy would start every account again from zero.
        for row in sql.run("SELECT name,payload FROM graft_fact WHERE tenant=? AND namespace='policy-documents'",
                           TENANT).fetchall():
            shared = new.rules.keys() & json.loads(row["payload"])[-1]["rules"].keys()
            if row["name"] != new.name and shared:
                raise ValueError(f"{', '.join(sorted(shared))} belongs to policy {row['name']} on this ledger, and "
                                 f"this file is policy {new.name}. Restore that ID, or name each function in one "
                                 "file only")
        if pinned == binding and versions:
            return
        if versions:
            self._replace(sql, versions[-1], pinned)
        elif pinned and pinned != binding:
            raise ValueError(f"this ledger was created with another version of policy {new.name} and has no copy of "
                             "it. Restore that file")
        documents = self.ledger.fact(sql, TENANT, "policy-documents", new.name, [])
        self.ledger.put(sql, TENANT, "policy-documents", new.name, [*documents, document])
        self.ledger.put(sql, TENANT, "policy", new.name, binding)

    def _replace(self, sql, old, pinned):
        new = self.policy
        if self.tool not in old.rules and new.version <= old.version:
            raise ValueError(f"policy {new.name} is active on this ledger without a rule for {self.tool}. Put both "
                             "rules in one file with a higher version, or give this tool a policy with its own ID")
        if new.version <= old.version:
            raise ValueError(f"version {old.version} of policy {new.name} is active on this ledger and this file "
                             "differs from it. Restore that file, or raise the version to put this one in force")
        if new.unit != old.unit:
            raise ValueError(f"the amounts in this ledger are in {old.unit}, a new version cannot change the unit")
        for tool in old.rules:
            calls = (TENANT, len(tool) + 1, tool + "/")
            if not sql.one("SELECT tx FROM graft_tx WHERE tenant=? AND substr(idem,1,?)=? LIMIT 1", *calls):
                continue
            # Business keys belong to the function name. Under a new name every past action could be sent again, and
            # nobody could settle an unresolved one.
            if tool not in new.rules or _gateway_only(new.rules[tool]):
                raise ValueError(f"version {new.version} of policy {new.name} has no usable rule for {tool}, which "
                                 "has calls on this ledger. Keep its rule and the function's name")
            sql.run(
                "UPDATE graft_budget SET ceiling=?, seconds=? WHERE tenant=? AND bucket IN "
                "(SELECT bucket FROM graft_tx WHERE tenant=? AND substr(idem,1,?)=?)",
                new.limit, new.window, TENANT, *calls,
            )
        self.ledger.put(sql, TENANT, "policy-retired", old.sha256, pinned)
        log.warning("policy %s: version %d replaces version %d", new.name, new.version, old.version)

    def _bind(self, args, kwargs):
        try:
            bound = self.signature.bind(*args, **kwargs)
        except TypeError:
            if IDEMPOTENCY not in self.signature.parameters:
                raise
            # The caller may leave out a required idempotency key, because graft supplies it.
            bound = self.signature.bind(*args, **{**kwargs, IDEMPOTENCY: ""})
        bound.apply_defaults()
        extra = bound.arguments.get(self.extra, {})
        if clash := extra.keys() & (bound.arguments.keys() - {self.extra}):
            # Possible with positional-only parameters. The checks would read one value and the provider the other.
            raise TypeError(f"{self.tool} got two values for {', '.join(sorted(clash))}")
        named = {}
        try:
            # The provider gets a copy as well, so nothing that changes an argument later can change the action.
            for values in (bound.arguments, extra):
                for name, value in values.items():
                    if value is not extra and name != IDEMPOTENCY and name not in self.ignore:
                        named[name] = values[name] = copy.deepcopy(value)
            return bound, json.loads(canonical(named))
        except (TypeError, ValueError, copy.Error) as exc:
            raise TypeError(f"{self.tool} takes only JSON values, exclude others with ignore=") from exc

    def _pick(self, name, args):
        source = self.sources[name]
        if isinstance(source, str) and source not in args:
            raise TypeError(f"{self.tool} needs the argument {source}")
        value = args[source] if isinstance(source, str) else source(dict(args))
        if not isinstance(source, str) and value != source(dict(args)):
            raise ValueError(f"{name} must depend on the arguments only, it changed between two reads")
        try:
            if name == "amount":
                return integer(value)
            return self._name(value)
        except ValueError as exc:
            expected = (f"a positive whole number of {self.policy.unit}" if name == "amount"
                        else "1 to 160 letters, digits or . _ : / -")
            raise ValueError(f"{name} must be {expected}") from exc

    @staticmethod
    def _name(value):
        return identifier(str(value) if type(value) is int else value)

    def _slot(self, sql, key):
        attempt = self.ledger.fact(sql, TENANT, "protect-attempt", f"{self.tool}/{key}", 1)
        return f"{self.tool}/{key}/{attempt}"

    def _idempotency(self, slot):
        # Derived, not random: a provider can still recognize the action if this ledger is lost.
        return digest(["graft-protect/1", self.policy.name, slot])[:32]

    @staticmethod
    def _row(sql, slot):
        return sql.one("SELECT * FROM graft_tx WHERE tenant=? AND idem=?", TENANT, slot)

    @staticmethod
    def _answer(key, status, reason="", transaction=None, reference=None, replay=False):
        return {"status": status, "reason": reason, "key": key, "transaction": transaction,
                "reference": reference, "replay": replay}

    def _late(self, sql, key):
        """The conflict record of any attempt for this key that was paid after graft recorded FAILED."""
        if not (late := {row["tx"]: row for row in self.ledger._conflicts(sql, TENANT)}):
            return None
        last = int(self._slot(sql, key).rpartition("/")[2])
        rows = (self._row(sql, f"{self.tool}/{key}/{attempt}") for attempt in range(1, last + 1))
        return next((late[row["tx"]] for row in rows if row and row["tx"] in late), None)

    def _recorded(self, key, slot, intent=None, *, replay=True):
        with self.ledger.atomic(TENANT) as (sql, _):
            if late := self._late(sql, key):
                return self._answer(key, "UNKNOWN", LATE, late["tx"], late["reference"], replay)
            row = self._row(sql, slot)
            if row is None:
                return None
            if intent and not json.loads(row["context"])["resource"].startswith(intent + "/"):
                return self._answer(key, "DENIED", "key_already_bound")
            reference = self.ledger.fact(sql, TENANT, "protect-reference", f"{row['tx']}/{row['status']}")
        reason = OPEN if row["status"] in HELD else row["reason"]
        return self._answer(key, row["status"], reason, row["tx"], reference, replay)

    def _gateway(self, account, provider=None, *, policy=None):
        """Three separate principals, scoped to one account and valid for this call."""
        now, policy = int(time.time()), policy or self.policy
        credentials = {
            kid: (Principal(TENANT, kid, kid + "-agent", SERVICE, self.rule.role, frozenset({scope}), SERVICE,
                            now + 3600, frozenset({account}), per_minute=10**9), self.secrets[kid])
            for kid, scope in (("intake", "admin"), ("caller", "execute/" + self.tool), ("operator", "reconcile"))
        }
        grant = PolicyGrant.pin(OWNER, TENANT, SERVICE, policy, 0, now + 7200)
        authority = Authority(self.ledger, SERVICE, credentials, grants=[grant])
        return Gateway(authority, policy, provider, mode=self.mode)

    def _sign(self, kid, scope, payload):
        return sign_request(self.secrets[kid], kid, uuid.uuid4().hex, int(time.time()), SERVICE, scope, payload)

    def _look_up(self, args):
        found = self.case(dict(args)) if self.case else {}
        if type(found) is not dict or not self.needs <= found.keys() <= {"facts", "state", "created", "owed"}:
            raise ValueError(f"case must return a dict with {', '.join(sorted(self.needs)) or 'nothing required'}")
        return found

    def _provision(self, gateway, resource, account, found):
        fields = {
            "resource": resource, "account": account, "created": found.get("created", 0),
            "facts": found.get("facts", {}), "state": found.get("state", "open"),
            "obligations": {self.rule.fulfills: found["owed"]} if self.rule.fulfills else {},
        }
        gateway.provision(self._sign("intake", "admin", {**fields, "policy": self.policy.sha256}), **fields)

    def call(self, args, kwargs):
        bound, named = self._bind(args, kwargs)
        key, amount = self._pick("key", named), self._pick("amount", named)
        with self.ledger.atomic(TENANT) as (sql, _):
            slot = self._slot(sql, key)
        if len(slot) > 160:
            raise ValueError(f"key is too long, {self.tool} takes at most {160 - len(slot) + len(key)} characters")
        intent = digest(named)
        if known := self._recorded(key, slot, intent):
            if self.resend_within and known["reason"] == OPEN:
                try:
                    return self._resend(bound, named, known, slot)
                except Exception:
                    log.warning("%s: not sent again", slot, exc_info=True)
            return known
        if outdated := self._outdated():
            raise outdated
        account, found = self._pick("account", named), self._look_up(named)
        if found.get("state") == "closed":
            return self._answer(key, "DENIED", "resource_unavailable")

        confirmed, stopped = [], []

        def send():
            if not self._may_send(key, slot, repeats=0):
                # Nothing has been sent by this process, and the ledger refuses this answer if a repeat was.
                stopped.append(True)
                return {"outcome": "declined", "reference": "not_sent"}
            reply = self._send(bound, slot)
            if type(reply) is dict and reply.get("outcome") == "confirmed":
                confirmed.append(reply)
            return reply

        def provider(tenant, tx, tool, _):
            return self._reply(tx, amount, slot, send, self.rule)

        gateway = self._gateway(account, provider)
        # A new record per attempt, so facts from an interrupted one are never reused.
        resource = f"{intent}/{uuid.uuid4().hex}"
        try:
            self._provision(gateway, resource, account, found)
        except Conflict as exc:
            raise self._outdated() or exc from None
        message = {"tool": self.tool, "arguments": {"resource": resource, "amount": amount, "unit": self.policy.unit}}
        request = self._sign("caller", "execute/" + self.tool, gateway.intent(slot, message))
        try:
            decision = gateway.call(request, slot, message)
        except UnknownOutcome as exc:
            log.warning("%s: the outcome could not be recorded", slot, exc_info=True)
            return (self._settled(key, slot, intent, *confirmed)
                    or stopped and self._recorded(key, slot, intent, replay=False)
                    or self._answer(key, "UNKNOWN", OPEN, exc.tx))
        except Conflict:
            # Another worker took this business key between our read and the reservation.
            if known := self._recorded(key, slot, intent):
                return known
            if outdated := self._outdated():
                raise outdated from None
            raise
        done = self._recorded(key, slot, intent, replay=decision["replay"])
        if confirmed and done["status"] != "CONFIRMED":
            return self._settled(key, slot, intent, *confirmed) or done
        return done

    def _outdated(self):
        with self.ledger.atomic(TENANT) as (sql, _):
            active = self.ledger.fact(sql, TENANT, "policy", self.policy.name)
        if active[2] != self.policy.sha256:
            return Conflict(f"version {active[1]} of policy {self.policy.name} is active, restart this worker with it")

    def _may_send(self, key, slot, repeats):
        """Asked right before the send. The process may have been suspended since it recorded the request, and the
        owner may have settled the action, or another worker may have repeated it, in the meantime."""
        with self.ledger.atomic(TENANT) as (sql, now):
            row = self._row(sql, slot)
            _, last, times = self.ledger._sent(sql, TENANT, row["tx"])
            return (row["status"] in HELD and times == repeats and now - last < SEND_SECONDS
                    and not self._late(sql, key))

    def _send(self, bound, slot):
        for values in (bound.arguments, bound.arguments.get(self.extra, {})):
            if IDEMPOTENCY in values:
                values[IDEMPOTENCY] = self._idempotency(slot)
        return self.fn(*bound.args, **bound.kwargs)

    def _resend(self, bound, named, known, slot):
        """Repeat an unresolved request under its own idempotency key, while the provider still remembers it."""
        found, tx = self._look_up(named), known["transaction"]
        with self.ledger.atomic(TENANT) as (sql, now):
            row = self.ledger._get(sql, TENANT, tx)
            first, last, times = self.ledger._sent(sql, TENANT, tx)
            sent_under = json.loads(row["context"])["policy_sha256"]
            active = self.ledger.fact(sql, TENANT, "policy", self.policy.name)[2]
            # The repeat can be on its way for as long as the first request, and must arrive before the key expires.
            expired = now + IN_FLIGHT_SECONDS - first >= self.resend_within
            running = row["status"] == "DISPATCHED" and now - last < IN_FLIGHT_SECONDS
            if (
                row["status"] not in HELD or expired or running or not sent_under == active == self.policy.sha256
                or self._late(sql, known["key"]) or not self._still_allowed(found, row["amount"], now)
            ):
                return known
            self.ledger.put(sql, TENANT, "resent", tx, {"last": now, "times": times + 1})
            item = self._item(sql, row)
        log.warning("%s: sending it again under the same idempotency key", slot)

        confirmed = []

        def again(_):
            if not self._may_send(known["key"], slot, repeats=times + 1):
                return None
            reply = self._send(bound, slot)
            if type(reply) is dict and reply.get("outcome") == "confirmed":
                confirmed.append(reply)
            # The provider may be refusing the repeat, not the action. Only the owner's lookup can settle a decline.
            return reply if type(reply) is not dict or confirmed else None

        done = self._reconcile(item, again, IN_FLIGHT_SECONDS)
        if confirmed and done["status"] != "CONFIRMED":
            return self._settled(known["key"], slot, digest(named), *confirmed) or done
        return done

    def _still_allowed(self, found, amount, now):
        """The first request may never have arrived, so the repeat needs the trusted facts to hold today as well."""
        record = {"state": found.get("state", "open"), "created": found.get("created", 0),
                  "facts": found.get("facts", {})}
        who = Authorization("caller", "caller-agent", SERVICE, self.rule.role, self.policy.sha256, TENANT, None)
        return record["state"] != "closed" and (not self.rule.fulfills or found["owed"] == amount) and not (
            self.rule.evaluate(amount=amount, identity=who, record=record, now=now, fulfilled=(), used=0,
                               minute_used=0, lifetime_used=0))

    def _settled(self, key, slot, intent, confirmed=None):
        """What was recorded while the call was running. FAILED is left out: this reply may contradict it.

        A lookup or a repeat without an answer moves the row, and the gateway then takes a good reply for a stale one.
        So a confirmation is offered once more for each status the row turns out to have.
        """
        tried = set()
        try:
            while confirmed:
                with self.ledger.atomic(TENANT) as (sql, _):
                    row = self._row(sql, slot)
                    item = self._item(sql, row)
                if row["status"] not in (*HELD, "FAILED") or row["status"] in tried:
                    break
                tried.add(row["status"])
                if row["status"] == "FAILED":
                    self._contradict(item, slot, confirmed)
                else:
                    self._reconcile(item, lambda _: confirmed, IN_FLIGHT_SECONDS)
            known = self._recorded(key, slot, intent, replay=False)
        except Exception:
            return None     # the ledger is unavailable, which is why the outcome could not be recorded
        return known if known and (known["status"] == "CONFIRMED" or known["reason"] == LATE) else None

    def _contradict(self, item, slot, confirmed):
        """Store a confirmation for an action already recorded as FAILED, see conflicts()."""
        tx = item["transaction"]
        proof = self._reply(tx, item["amount"], slot, lambda: confirmed, self.rule)
        try:
            self.ledger.transition(TENANT, tx, "CONFIRMED", expected=0, proof=proof)
        except Conflict:
            pass            # raised after it is stored

    def _reply(self, tx, amount, slot, ask, rule):
        """Turn the owner's reply into the gateway's evidence shape. The gateway still decides what it proves."""
        try:
            reply = ask()
            if type(reply) is dict and reply.get("outcome") == "confirmed":
                digest(reply.get("facts"))      # raises for a value the record cannot hold, such as a date
        except Exception:
            log.warning("%s: no usable reply, the outcome is unknown", slot, exc_info=True)
            raise
        ack = None
        if inspect.isawaitable(reply):
            if inspect.iscoroutine(reply):
                reply.close()
            log.warning("%s: the function returned a coroutine that never ran. It must be synchronous", slot)
        if type(reply) is dict and reply.get("outcome") == "confirmed":
            reference = reply.get("reference")
            ack = {"transaction": tx, "outcome": "confirmed",
                   "amount": reply.get("amount", amount if self.counted else None),
                   "reference": str(reference) if type(reference) is int else reference,
                   "facts": reply.get("facts", {})}
        elif type(reply) is dict and reply.get("outcome") == "declined" and reply.get("authoritative", True) is True:
            ack = {"transaction": tx, "outcome": "not_applied", "authoritative": True, "amount": amount,
                   "reference": reply.get("reference", "declined")}
        status = validate_ack(ack, tx, amount, rule.postconditions)
        if status == "UNKNOWN":
            log.warning("%s: the outcome is unknown. A confirmation needs outcome, a reference as text or a whole "
                        "number, amount %s%s", slot, amount, "".join(f", {k}" for k, _ in rule.postconditions))
        else:
            with self.ledger.atomic(TENANT) as (sql, _):
                if self.ledger._get(sql, TENANT, tx)["status"] in HELD:
                    self.ledger.put(sql, TENANT, "protect-reference", f"{tx}/{status}", ack["reference"])
        return ack

    def unresolved(self):
        """Actions that may have happened. Each keeps its amount on hold and its business key blocked."""
        marks = ",".join("?" * len(HELD))
        with self.ledger.atomic(TENANT) as (sql, _):
            rows = sql.run(
                f"SELECT * FROM graft_tx WHERE tenant=? AND status IN ({marks}) ORDER BY updated,tx",
                TENANT, *HELD,
            ).fetchall()
            return [{**item, "status": row["status"], "since": row["updated"]}
                    for row in rows if (item := self._item(sql, row))]

    def conflicts(self):
        """Actions the provider confirmed after graft had recorded FAILED. The money moved.

        Their business keys stay blocked, and the amounts are missing from the accounts' limits. Check whether a
        second attempt was paid before the confirmation came in, and correct that with the provider.
        """
        with self.ledger.atomic(TENANT) as (sql, _):
            found = [(late, self._item(sql, self.ledger._get(sql, TENANT, late["tx"])))
                     for late in self.ledger._conflicts(sql, TENANT)]
        return [{**item, "reference": late["reference"], "recorded": late["recorded"]} for late, item in found if item]

    def _item(self, sql, row):
        context = json.loads(row["context"])
        if context["tool"] != self.tool:
            return None
        _, last, times = self.ledger._sent(sql, TENANT, row["tx"])
        return {
            "key": row["idem"].removeprefix(self.tool + "/").rpartition("/")[0],
            "transaction": row["tx"], "last_sent": last, "resent": times,
            "idempotency_key": self._idempotency(row["idem"]),
            "amount": row["amount"], "unit": self.policy.unit,
            "account": self.ledger.fact(sql, TENANT, "resource", context["resource"])["account"],
        }

    def reconcile(self, lookup, *, key=None, min_age=IN_FLIGHT_SECONDS):
        """Ask the provider what happened to each unresolved action, or to the one named by `key`.

        `lookup` gets one item of `unresolved()` and answers like the function: confirmed, or declined when the
        provider says it did not and will not act. "Not found" is not that answer while the request may still be
        on its way, so return None. An action last sent less than min_age seconds ago can only be confirmed.
        """
        results, key = [], None if key is None else self._name(key)
        for item in self.unresolved():
            if key is None or item["key"] == key:
                results.append(self._reconcile(item, lookup, min_age))
        return results

    def _reconcile(self, item, lookup, min_age):
        tx = item["transaction"]
        with self.ledger.atomic(TENANT) as (sql, _):
            row, versions = self.ledger._get(sql, TENANT, tx), self._versions(sql)
        # Settled under the version that allowed it, which may have asked for other facts in the confirmation.
        slot, sent_under = row["idem"], json.loads(row["context"])["policy_sha256"]
        policy = next((policy for policy in versions if policy.sha256 == sent_under), self.policy)
        try:
            self._gateway(item["account"], policy=policy).reconcile(
                self._sign("operator", "reconcile", {"tx": tx}), tx,
                lambda *_: self._reply(tx, item["amount"], slot, lambda: lookup(dict(item)),
                                         policy.rules[self.tool]), min_age=min_age,
            )
        except Conflict as exc:
            log.warning("%s: not settled, %s", slot, exc)
        return self._recorded(item["key"], slot, replay=False)

    def allow_retry(self, key):
        """Operator decision: the business key may be tried once more, also with corrected arguments.

        Only after DENIED or FAILED, where nothing was applied. The next attempt gets a new idempotency key.
        """
        key = self._name(key)
        with self.ledger.atomic(TENANT) as (sql, _):
            if self._late(sql, key):
                raise Conflict("the provider confirmed an earlier attempt after all, see conflicts()")
            slot = self._slot(sql, key)
            row = self._row(sql, slot)
            if row is None or row["status"] not in ("DENIED", "FAILED"):
                raise Conflict("only a denied or declined action can be tried again")
            self.ledger.put(sql, TENANT, "protect-attempt", f"{self.tool}/{key}", int(slot.rpartition("/")[2]) + 1)

    def export(self, folder):
        """Write the signed record for `graft verify-chain` and return its root. Keep the root somewhere else.

        The chain verifies only when nothing is unresolved, so call reconcile() first.
        """
        from graft.evidence import Trust, merkle

        if not self.ledger.signer:
            raise ValueError("pass keys= to protect() to keep a signed record")
        receipts = [row["receipt"] for row in self.ledger.history(TENANT) if row["receipt"]]
        root, signer = merkle(receipts), self.ledger.signer
        folder = Path(folder)
        folder.mkdir(mode=0o700)
        (folder / "chain.json").write_bytes(canonical(receipts))
        (folder / "trust.json").write_bytes(canonical(Trust.pair(signer.public, signer.execution_public).document()))
        return root
