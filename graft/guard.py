"""One trusted session per guard. Only the sandbox simulates, the supplied callback performs live I/O."""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import json
import re
import threading
from decimal import Decimal
from pathlib import Path

from graft import signing

DOMAIN = b"graft action v1\n"
MODES = ("shadow", "enforce", "enforce+receipt")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def seal(body, key: Path):
    ed, ser = signing._crypto()
    private = ser.load_pem_private_key(key.read_bytes(), password=None)
    if not isinstance(private, ed.Ed25519PrivateKey):
        raise ValueError("expected an Ed25519 signing key")
    signature = private.sign(DOMAIN + canonical(body))
    return {"body": body, "signature": base64.b64encode(signature).decode()}


def verify(receipt, public):
    try:
        body = receipt["body"]
        return (
            set(receipt) == {"body", "signature"}
            and body["format"] == "graft-action/1"
            and body["decision"] == "allowed"
            and signing.verify(public, DOMAIN + canonical(body), base64.b64decode(receipt["signature"], validate=True))
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def exposure(args):
    """Cents named by an `amount` in dollars, or in cents with unit="USD.cent". None when no amount is recognized."""
    try:
        amount = Decimal(str(args["amount"]))
        scale = {"USD.cent": 1, "USD": 100}.get(args.get("unit", args.get("currency", "USD")))
        if scale and args.get("currency", "USD") == "USD" and amount.is_finite() and 0 < amount * scale <= 10**14:
            return int((amount * scale).to_integral_value(rounding="ROUND_HALF_UP"))
    except (ArithmeticError, KeyError, TypeError, AttributeError):
        pass
    return None


def _same(tool, args):
    """Identity of a call. Values JSON cannot hold, such as Decimal, compare by their repr."""
    return hashlib.sha256(json.dumps([tool, args], sort_keys=True, default=repr).encode()).hexdigest()


def _refused(reply):
    return isinstance(reply, dict) and (reply.get("error") or reply.get("isError") or reply.get("ok") is False)


class Guard:
    def __init__(self, sandbox, *, session, mode="shadow", key=None, upstream_read_receipt_sha256=None,
                 allow_repeats=False):
        missing = [name for name in ("tools", "state", "call", "preconditions") if not hasattr(sandbox, name)]
        if missing:
            raise TypeError(f"{type(sandbox).__name__} needs {', '.join(missing)}, see docs/guard.md")
        if mode not in MODES or not isinstance(session, str) or not session:
            raise ValueError("invalid mode or session")
        if upstream_read_receipt_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", upstream_read_receipt_sha256):
            raise ValueError("invalid upstream digest")
        if mode == "enforce+receipt" and key is None:
            raise ValueError("signing key required")
        self.box, self.mode, self.session = copy.deepcopy(sandbox), mode, session
        self.key, self.upstream = key, upstream_read_receipt_sha256
        self.lock = threading.Lock()
        self.events = []
        self.receipts = []
        self.uncertain = False
        self.pending = None
        self.changed = False
        self.seen = set()
        self.allow_repeats, self.applied = allow_repeats, set()

    def handoff(self):
        with self.lock:
            if self.changed or self.uncertain:
                raise ValueError("reconcile before handoff")
            return copy.deepcopy(self.box.state)

    def reconcile(self, applied):
        """Settle the uncertain write after asking the system of record. `applied` says whether it took effect."""
        if type(applied) is not bool:
            raise TypeError("applied must be True or False")
        with self.lock:
            if self.pending is None:
                raise ValueError("no uncertain write to reconcile")
            trial, call, request_id = self.pending
            if applied:
                self._commit(trial, call, request_id)
            self.uncertain, self.pending = False, None

    def _commit(self, trial, call, request_id):
        self.box, self.changed = trial, True
        self.applied.add(call)
        if isinstance(request_id, (str, int)):
            self.seen.add(request_id)

    def _reads(self, tool):
        # Only a sandbox that lists its mutating tools can say that another tool is safe to run now.
        mutating = getattr(self.box, "mutating", None)
        return mutating is not None and tool not in mutating

    def invoke(self, tool, args, execute=None, *, request_id=None):
        with self.lock:
            if self.uncertain and self.mode != "shadow" and not self._reads(tool):
                return {"error": "reconciliation_required", "hint": "verify upstream state before retrying"}
            trial = None
            reason = None
            result = None
            failure = None
            call = None
            try:
                trial = copy.deepcopy(self.box)
                known = {t["function"]["name"] for t in trial.tools}
                if tool not in known:
                    reason = "unknown tool"
                elif not isinstance(args, dict) or not isinstance(request_id, (str, int, type(None))):
                    reason = "invalid request"
                elif request_id is not None and request_id in self.seen:
                    reason = "request already applied"
                else:
                    reason = trial.preconditions(tool, args)
                if not reason or self.mode == "shadow":
                    result = trial.call(tool, copy.deepcopy(args))
                    if _refused(result):
                        reason = reason or "tool refused the request"
                        trial = None
                    elif trial.state != self.box.state:
                        call = _same(tool, args)
                        if call in self.applied and not self.allow_repeats:
                            reason = reason or "the same call was already applied in this session"
            except Exception as exc:
                reason = reason or "invalid arguments or policy evaluation failure"
                failure = f"{type(exc).__name__}: {exc}"
                trial = None
            risk = exposure(args) if reason else 0
            if reason and hasattr(self.box, "exposure_cents"):
                try:
                    risk = self.box.exposure_cents(tool, args)
                except (KeyError, AttributeError, TypeError):
                    risk = None
            self.events.append(
                {
                    "session": self.session,
                    "tool": tool,
                    "violation": bool(reason),
                    "exposure_cents": risk or 0,
                    "unpriced": risk is None,
                    # For the operator. The agent sees only the generic hint.
                    "failure": failure,
                }
            )
            if reason and self.mode != "shadow":
                return {"error": "policy_refused", "hint": reason, "untouched": True}
            if trial is None and execute is None:
                return {"error": "sandbox_refused", "hint": reason}
            changing = trial is not None and trial.state != self.box.state
            if changing and self.uncertain and self.mode != "shadow":
                return {"error": "reconciliation_required", "hint": "verify upstream state before retrying"}
            body = None
            if self.mode == "enforce+receipt":
                body = {
                    "format": "graft-action/1",
                    "session": self.session,
                    "sequence": len(self.receipts) + 1,
                    "request_id": request_id,
                    "tool": tool,
                    "arguments_sha256": digest(args),
                    "before": digest(self.box.state),
                    "after": digest(trial.state),
                    "decision": "allowed",
                    "policy_sha256": digest(self.box.precondition_rules),
                    "previous": digest(self.receipts[-1]) if self.receipts else None,
                }
                if self.upstream:
                    body["upstream_read_receipt_sha256"] = self.upstream
                # Validate the signer before any external write.
                seal(body, self.key)
            try:
                reply = execute() if execute is not None else result
                if _refused(reply):
                    self._doubt(changing, trial, call, request_id)
                    return reply
                if body:
                    self.receipts.append(seal({**body, "result_sha256": digest(reply)}, self.key))
            except BaseException:
                self._doubt(changing, trial, call, request_id)
                raise
            if changing:
                self._commit(trial, call, request_id)
                return reply
            if trial is not None:
                self.box = trial
            self.changed |= trial is None and execute is not None
            if isinstance(request_id, (str, int)):
                self.seen.add(request_id)
            return reply

    def _doubt(self, changing, trial, call, request_id):
        if changing:
            self.uncertain = True
            # Shadow forwards later writes too, so no single state is waiting to be settled there.
            self.pending = (trial, call, request_id) if self.mode != "shadow" else None

    def wrap(self, tool):
        def decorate(fn):
            @functools.wraps(fn)
            def guarded(**kwargs):
                return self.invoke(tool, kwargs, lambda: fn(**kwargs))

            return guarded

        return decorate

    def intercept(self, call, dispatch):
        data = call.get("function", call)
        args = data.get("arguments", data.get("input", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                pass  # invoke records the malformed argument and preserves shadow forwarding
        return self.invoke(data["name"], args, lambda: dispatch(data["name"], args), request_id=call.get("id"))


def report(sessions):
    events = [e for s in sessions for e in s.events]
    return {
        "sessions": len(sessions),
        "calls": len(events),
        "violations": sum(e["violation"] for e in events),
        "attempted_usd_cents": sum(e["exposure_cents"] for e in events),
        "unpriced_violations": sum(e["unpriced"] for e in events),
    }
