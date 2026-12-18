"""Synthetic tenant, accounts and fresh in-memory credentials for transaction boundary tests."""

import secrets
import uuid
from dataclasses import asdict, replace

from graft.gateway import Gateway
from graft.identity import Authority, PolicyGrant, Principal, sign_request
from graft.ledger import Ledger
from graft.policy import compile_policy


class Fixture:
    def __init__(self, path, *, signer=None, mode="enforce", upstream=None, spec=None, clock=None):
        self.now = int(clock()) if clock else 1800000000
        self.spec = spec or {
            "format": "graft-policy/1", "id": "billing", "unit": "USD.cent", "version": 1,
            "limit": 25000, "window_seconds": 30,
            "rules": {"refund": {"role": "support", "maximum": 20000, "facts": {"paid": True}, "fulfills": "cash"}},
        }
        self.policy = compile_policy(self.spec)
        self.ledger = Ledger(path, clock=clock or (lambda: self.now), signer=signer)
        self.grants = [PolicyGrant.pin("publisher", t, "desk", self.policy, 0, self.now + 7200) for t in ("a", "b")]
        self.credentials = {}
        self.log = []
        for kid, tenant, human, agent, scopes, accounts in (
            ("admin", "a", "clerk", "intake", {"admin"}, {"owner", "private"}),
            ("agent", "a", "user", "planner", {"execute/refund"}, {"owner"}),
            ("next", "a", "user", "second", {"execute/refund"}, {"owner"}),
            ("supervisor", "a", "approver", "office", {"approve"}, {"owner"}),
            ("reviewer", "a", "reviewer", "oversight", {"review", "audit", "reconcile"}, {"owner"}),
            ("auditor", "a", "audit", "observer", {"audit"}, {"owner"}),
            ("self", "a", "user", "internal", {"approve"}, {"owner"}),
            ("other", "b", "user", "planner", {"execute/refund"}, {"owner"}),
        ):
            principal = Principal(tenant, human, agent, "executor", "support", frozenset(scopes),
                                  "desk", self.now + 3600, frozenset(accounts))
            self.credentials[kid] = (principal, secrets.token_bytes(32))
        self.auth = Authority(self.ledger, "desk", self.credentials, grants=self.grants)
        self.gateway = self.install(mode, upstream)

    def install(self, mode, upstream=None):
        return Gateway(self.auth, self.policy, self.apply if mode != "shadow" else None, mode=mode, upstream=upstream)

    def apply(self, tenant, tx, tool, args):
        ack = {"transaction": tx, "amount": args["amount"], "reference": "record-" + tx, "outcome": "confirmed"}
        self.log.append(ack)
        return ack

    def sign(self, kid, scope, payload, **kw):
        req = sign_request(self.credentials[kid][1], kid, uuid.uuid4().hex, self.now, "desk", scope, payload)
        return replace(req, **kw)

    def provision(self, resource="r", *, account="owner", cash=20000, paid=True, obligations=None):
        fields = {
            "resource": resource, "account": account, "created": self.now, "state": "open",
            "facts": {"paid": paid}, "obligations": {"cash": cash} if obligations is None else obligations,
        }
        req = self.sign("admin", "admin", {**fields, "policy": self.policy.sha256})
        self.gateway.provision(req, **fields)

    def message(self, resource="r", amount=20000):
        return {"tool": "refund", "arguments": {"amount": amount, "unit": "USD.cent", "resource": resource}}

    def request(self, key="key", kid="agent", *, gateway=None, resource="r", amount=20000):
        gateway = gateway or self.gateway
        message = self.message(resource, amount)
        return self.sign(kid, "execute/refund", gateway.intent(key, message)), key, message

    def rpc(self, **kw):
        req, key, msg = self.request(**kw)
        return {
            "jsonrpc": "2.0", "id": key, "method": "tools/call",
            "params": {"name": msg["tool"], "arguments": msg["arguments"],
                       "_meta": {"graft": {"auth": asdict(req), "key": key}}},
        }

    def approve(self, key="key", *, kid="supervisor", executor="agent", ttl=60, resource="r", amount=20000):
        proposal = self.gateway.intent(key, self.message(resource, amount))
        requester = self.credentials[executor][0].human
        expires = self.now + ttl
        data = {"intent": proposal, "requester": requester, "expires": expires, "executor_kid": executor}
        req = self.sign(kid, "approve", data)
        self.gateway.approve(req, proposal, requester, expires, executor_kid=executor)

    def review(self, action="inspect", *, resource="r", obligation=None, reason=""):
        data = {"action": action, "resource": resource, "obligation": obligation, "reason": reason}
        req = self.sign("reviewer", "audit" if action == "inspect" else "review", data)
        return self.gateway.review(req, **data)
