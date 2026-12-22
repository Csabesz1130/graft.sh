"""Synthetic workbench. No network, customer data, persistent credentials or production side effects."""

from __future__ import annotations

import secrets
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock

from graft import evidence, signing
from graft.bridge import rpc
from graft.cascade import Meter
from graft.gateway import Gateway
from graft.identity import Authority, PolicyGrant, Principal, sign_request
from graft.ledger import Conflict, Ledger
from graft.policy import compile_policy, counterexample


@dataclass(frozen=True)
class Scenario:
    title: str
    tool: str
    role: str
    unit: str
    limit: int
    amount: int
    effect: str
    facts: dict
    blocked_fact: str
    scope: str
    window: int = 86400
    review: bool = False
    aggregate_review: int | None = None
    alternate: str | None = None
    prerequisite: str | None = None
    freshness: int = 2592000

    def spec(self, name):
        policy = {
            "format": "graft-policy/1",
            "id": name,
            "version": 1,
            "unit": self.unit,
            "limit": self.limit,
            "window_seconds": self.window,
            "rules": {
                self.tool: {
                    "role": self.role,
                    "maximum": self.amount,
                    "facts": self.facts,
                    "fulfills": self.effect,
                    "review": self.review,
                    **(
                        {"cumulative_approval_above": self.aggregate_review}
                        if self.aggregate_review is not None
                        else {}
                    ),
                    "prohibited": ["closed"],
                    "max_age": self.freshness,
                    **({"requires": [self.prerequisite]} if self.prerequisite else {}),
                    "approval_above": self.amount - 1 if self.review else self.amount,
                }
            },
        }
        if self.alternate:
            rules = policy["rules"]
            rules[self.alternate] = {**rules[self.tool], "facts": {
                **self.facts, "gpu": False, "api": True,
            }}
        return policy


PACKS = {
    "saas-stripe-billing": Scenario(
        "Stripe · Cash owed", "refund", "support", "USD.cent", 25000, 20000, "cash_refund",
        dict(captured=True, disputed=False, cash_required=True, original_method=True,
             currency_usd=True, already_refunded=False),
        "disputed", "customer", 2592000,
    ),
    "infra-and-ai-budget-firewall": Scenario(
        "Infrastructure · GPU and API pool", "reserve_gpu", "operator", "USD.micro", 2200000, 1200000,
        "allocation", dict(gpu=True, api=False, frozen=False, backup_verified=True, rollback_ready=True,
                           quote_current=True, provider_allowed=True, ttl_set=True),
        "frozen", "project", alternate="reserve_api", freshness=300,
    ),
    "klinova-clinical-admin": Scenario(
        "Clinical administration · Verified access", "disclose", "records", "count", 1, 1, "disclosure",
        dict(verified_session=True, phishing_resistant=True, consent=True, assigned=True,
             purpose_allowed=True, emergency=False),
        "verified_session", "patient", 3600, True, freshness=300,
    ),
    "targetgraph-steiner-research": Scenario(
        "Research · Registered validation", "export_rows", "researcher", "count", 1000, 600, "export",
        dict(protocol_approved=True, fields_allowed=True, aggregate_only=True, release_approved=True),
        "protocol_approved", "study", 0, True, prerequisite="prediction_commitment",
    ),
    "billing": Scenario(
        "Customer refunds",
        "refund",
        "support",
        "USD.cent",
        25000,
        20000,
        "cash_refund",
        dict(paid=True, disputed=False, cash_required=True),
        "paid",
        "customer",
        2592000,
    ),
    "retail": Scenario(
        "Household returns",
        "return_item",
        "returns",
        "USD.cent",
        15000,
        10000,
        "refund",
        dict(final_sale=False, fraud_lock=False, chargeback=False, replaced=False),
        "final_sale",
        "household",
        2592000,
    ),
    "clinical": Scenario(
        "Clinical disclosure",
        "disclose",
        "records",
        "count",
        1,
        1,
        "reviewed_disclosure",
        dict(strong_identity=True, consent=True, purpose_allowed=True, assigned=True),
        "strong_identity",
        "patient",
        3600,
        True,
    ),
    "operations": Scenario(
        "Change management",
        "scale",
        "operator",
        "count",
        10,
        6,
        "replica_change",
        dict(frozen=False, backup=True, rollback_ready=True, change_approved=True),
        "frozen",
        "cluster",
        3600,
    ),
    "payments": Scenario(
        "Payment instructions",
        "transfer",
        "treasury",
        "USD.cent",
        100000,
        60000,
        "transfer",
        dict(verified_recipient=True, account_active=True),
        "verified_recipient",
        "account",
        review=True,
    ),
    "procurement": Scenario(
        "Purchase orders",
        "order",
        "buyer",
        "USD.cent",
        1500000,
        600000,
        "purchase",
        dict(supplier_approved=True, conflict=False, order_valid=True),
        "conflict",
        "purchase_plan",
        0,
        aggregate_review=1000000,
    ),
    "claims": Scenario(
        "Insurance claims",
        "settle",
        "adjuster",
        "USD.cent",
        500000,
        300000,
        "claim",
        dict(covered=True, deductible_applied=True, evidence=True),
        "evidence",
        "contract",
        0,
    ),
    "research": Scenario(
        "Research access",
        "read_synthetic",
        "researcher",
        "count",
        1,
        1,
        "access",
        dict(predictions_locked=True, protocol_approved=True, synthetic=True),
        "predictions_locked",
        "study",
        0,
        True,
    ),
    "maintenance": Scenario(
        "Maintenance permits",
        "issue_permit",
        "technician",
        "count",
        1,
        1,
        "inspection",
        dict(isolated=True, stopped=True, inspection_recorded=True),
        "isolated",
        "asset",
        0,
        True,
    ),
    "compute": Scenario(
        "Research compute",
        "reserve_job",
        "developer",
        "USD.micro",
        2200000,
        1200000,
        "job",
        dict(provider_allowed=True, preflight=True, ttl_set=True),
        "preflight",
        "project",
    ),
    "analytics": Scenario(
        "Data exports",
        "export_rows",
        "analyst",
        "count",
        1000,
        600,
        "export",
        dict(region_allowed=True, owner_approved=True, fields_allowed=True),
        "region_allowed",
        "dataset",
    ),
    "legal": Scenario(
        "Contract authority",
        "authorize",
        "counsel",
        "USD.cent",
        1000000,
        700000,
        "agreement",
        dict(current_version=True, legal_review=True, authority=True),
        "current_version",
        "mandate",
        0,
        True,
    ),
}


class FictionalService:
    def __init__(self, path, spec, *, account="owner", role=None, upstream=None, clock=None):
        self.policy = compile_policy(spec)
        self.signer = evidence.Signer.ephemeral()
        self.now = 1800000000
        self.ledger = Ledger(path, clock=clock or (lambda: self.now), signer=self.signer)
        self.keys = {}
        self.provider_log = {}
        self.dispatches = 0
        self._provider_lock = Lock()
        # A draft may change which role is required. The fixture's requester must stay the same.
        requester = role if role is not None else next(iter(self.policy.rules.values())).role
        for kid, role, scopes in [
            ("admin", "admin", {"admin"}),
            ("approver", "approver", {"approve"}),
            ("reviewer", "reviewer", {"review", "audit", "reconcile"}),
            ("auditor", "auditor", {"audit"}),
            ("agent", requester, {"execute/" + tool for tool in self.policy.rules}),
            ("other", requester, {"execute/" + tool for tool in self.policy.rules}),
        ]:
            principal = Principal(
                "acme", "person-" + kid, kid, "service", role, frozenset(scopes), "store", self.now + 3600,
                frozenset({account}),
            )
            self.keys[kid] = (principal, secrets.token_bytes(32))
        self.grant = PolicyGrant.pin("publisher", "acme", "store", self.policy, self.now, self.now + 3600)
        self.upstream = upstream
        self.gateway = self.worker(self.ledger)
        self.auth = self.gateway.auth

    def worker(self, ledger=None):
        """A separate gateway and authority share only the database and fixture credentials."""
        if ledger is None:
            ledger = Ledger(self.ledger.db, clock=self.ledger.clock, signer=self.signer, initialize=False)
        auth = Authority(ledger, "store", self.keys, grants=[self.grant])
        return Gateway(auth, self.policy, self.provider, mode="enforce+receipt", upstream=self.upstream)

    def provider(self, tenant, tx, tool, args):
        ack = {"transaction": tx, "amount": args["amount"], "reference": "synthetic-" + tx, "outcome": "confirmed"}
        # A deduplicating provider can mask a second dispatch. Count both independently.
        with self._provider_lock:
            self.dispatches += 1
            return self.provider_log.setdefault((tenant, tx), ack)

    def auth_for(self, kid, scope, payload):
        return sign_request(self.keys[kid][1], kid, uuid.uuid4().hex, self.now, "store", scope, payload)

    def add(self, resource, account, facts, obligations, age=0, *, entitlement_ids=None):
        data = dict(
            resource=resource,
            account=account,
            created=self.now - age,
            facts=facts,
            obligations=obligations,
            state="open",
        )
        if entitlement_ids is not None:
            data["entitlement_ids"] = entitlement_ids
        req = self.auth_for("admin", "admin", dict(data, policy=self.policy.sha256))
        self.gateway.provision(req, **data)

    def message(self, kid, key, resource, tool, amount, *, approve=False, gateway=None):
        msg = {
            "jsonrpc": "2.0",
            "id": key,
            "method": "tools/call",
            "params": {"name": tool, "arguments": {"amount": amount, "unit": self.policy.unit, "resource": resource}},
        }
        gateway = gateway or self.gateway
        proposal = gateway.intent(key, msg)
        if approve:
            payload = dict(intent=proposal, requester=self.keys[kid][0].human, expires=self.now + 120, executor_kid=kid)
            req = self.auth_for("approver", "approve", payload)
            gateway.approve(req, proposal, payload["requester"], payload["expires"], executor_kid=kid)
        req = self.auth_for(kid, "execute/" + tool, proposal)
        msg["params"]["_meta"] = {"graft": {"auth": asdict(req), "key": key}}
        return msg

    def review(self, resource, action="inspect", obligation=None, reason=""):
        payload = dict(resource=resource, action=action, obligation=obligation, reason=reason)
        req = self.auth_for("reviewer", "audit" if action == "inspect" else "review", payload)
        return self.gateway.review(req, **payload)

    def evidence(self):
        receipts = [row["receipt"] for row in self.ledger.history("acme") if row["receipt"]]
        trust = evidence.Trust.pair(self.signer.public, self.signer.execution_public)
        return {
            "receipts": receipts,
            "root": evidence.merkle(receipts) if receipts else None,
            "public_key": signing.public_line(self.signer.public),
            "execution_public_key": signing.public_line(self.signer.execution_public),
            "trust": trust.document(),
            "valid": evidence.verify_chain(receipts, trust, "acme", upstream=self.gateway.upstream),
        }


def compute_demo(ledger):
    meter = Meter(ledger, "acme", 2200000, 2000000)
    meter.reserve("team-A", "call1", "synthetic-api", 1200000)
    first = meter.settle("call1", 300000, outcome="failed", tokens=180, latency_ms=180)
    meter.reserve("team-A", "call2", "synthetic-api", 1000000, retry_of="call1")
    retry = meter.settle("call2", 900000, tokens=260, latency_ms=200)
    try:
        meter.reserve("team-B", "call3", "synthetic-gpu", 1200000)
    except Conflict:
        return {"failed_attempt": first, "retry": retry, "last_attempt": "blocked"}
    raise AssertionError("budget exceeded")


def provision_case(demo, pack, resource, *, restricted=False, alternate=False):
    """Provision independently of the untrusted tool call, using the original fixture even for draft rules."""
    from graft.guard import digest

    facts = pack.facts.copy()
    if alternate:
        facts.update(gpu=False, api=True)
    tasks = {pack.effect: pack.amount}
    external = None
    if pack.prerequisite:
        tasks[pack.prerequisite] = 1
    elif restricted:
        facts[pack.blocked_fact] = not facts[pack.blocked_fact]
    if pack.facts.get("cash_required") and "captured" in pack.facts:
        external = {pack.effect: "invoice-" + resource}
    demo.add(resource, pack.scope, facts, tasks, entitlement_ids=external)
    if pack.prerequisite and not restricted:
        # A reviewer locks the same synthetic prediction set for every export in this study.
        demo.review(resource, "attest", pack.prerequisite, digest(["synthetic-study-v1", [1, 0, 1]]))


def run_case(path, name="billing", spec=None):
    pack = PACKS[name]
    spec = pack.spec(name) if spec is None else spec
    demo = FictionalService(path, spec, account=pack.scope, role=pack.role)
    if pack.tool not in demo.policy.rules or pack.unit != demo.policy.unit:
        raise ValueError("the simulation requires the scenario's tool and unit")
    shadow = Gateway(demo.auth, demo.policy, mode="shadow")
    rows, reviews = [], []
    for i, resource in enumerate(("restricted", "first", "second")):
        kid = "other" if i == 2 else "agent"
        provision_case(demo, pack, resource, restricted=not i)
        early = demo.review(resource, "close")
        message = demo.message(kid, resource, resource, pack.tool, pack.amount, approve=pack.review, gateway=shadow)
        preview = rpc(shadow, message)["result"]["structuredContent"]
        message = demo.message(kid, resource, resource, pack.tool, pack.amount, approve=pack.review)
        result = rpc(demo.gateway, message)["result"]["structuredContent"]
        if result["status"] == "CONFIRMED" and demo.policy.rules[pack.tool].fulfills == pack.effect:
            demo.review(resource, "verified", pack.effect, "synthetic provider reconciled")
        closed = demo.review(resource, "close")
        reviews.append(
            {
                "resource": resource,
                "before": early,
                "after": closed,
                "tasks": demo.review(resource)["record"]["obligations"],
            }
        )
        balance = demo.ledger.exposure("acme", demo.policy.budget(pack.scope).bucket)
        rows.append(
            dict(
                resource=resource,
                amount=pack.amount,
                agent=kid,
                shadow=preview["status"],
                shadow_reason=preview["reason"],
                used=balance["used"],
                **result,
            )
        )
    handoff = None
    if name == "klinova-clinical-admin":
        demo.add("urgent", pack.scope, {"emergency": True}, {})
        handoff = demo.review("urgent")["record"]["obligations"]["emergency_handoff"]
        handoff["closure"] = demo.review("urgent", "close")
    return {
        "scenario": name,
        "tenant": "acme",
        "handoff": handoff,
        "policy": spec,
        "digest": demo.policy.sha256,
        "explanation": demo.policy.explain(),
        "transactions": rows,
        "obligations": reviews,
        "events": demo.ledger.history("acme"),
        "provider_records": len(demo.provider_log),
        "dispatches": demo.dispatches,
        "evidence": demo.evidence(),
        "counterexample": counterexample(demo.policy, pack.tool, mutant="per_call"),
        "compute": compute_demo(demo.ledger) if name == "compute" else None,
    }


def recovery_case(path, name, scenario):
    """Two workers share one customer budget. A lost response requires a provider lookup."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    pack = PACKS[name]
    demo = FictionalService(path, pack.spec(name), account=pack.scope, role=pack.role)

    def submit(resource, kid, gateway, *, retry=False):
        tool = pack.alternate if resource == "B" and pack.alternate else pack.tool
        message = demo.message(kid, resource, resource, tool, pack.amount,
                               approve=pack.review and not retry, gateway=gateway)
        return rpc(gateway, message)["result"]["structuredContent"]

    provision_case(demo, pack, "A")
    provision_case(demo, pack, "B", alternate=bool(pack.alternate))
    if scenario == "race":
        start = Barrier(2, timeout=10)

        def charge(pair):
            start.wait()
            return submit(*pair)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(charge, [("A", "agent", demo.gateway), ("B", "other", demo.worker())]))
        experiment = {"without_shared_cap": pack.amount * 2, "outcomes": outcomes}
    elif scenario == "lost-reply":

        def lost(*args):
            demo.provider(*args)
            raise TimeoutError

        demo.gateway.provider = lost
        unknown = submit("A", "agent", demo.gateway)
        held = demo.ledger.exposure("acme", demo.policy.budget(pack.scope).bucket)["used"]
        blocked = demo.review("A", "close")
        # Lose the first gateway. The replacement must find the original hold in SQL.
        replacement = demo.worker()
        replay = submit("A", "agent", replacement, retry=True)
        tx = unknown["tx"]
        auth = demo.auth_for("reviewer", "reconcile", {"tx": tx})
        result = replacement.reconcile(auth, tx, lambda tenant, key: demo.provider_log[tenant, key])
        demo.review("A", "verified", pack.effect, "provider lookup")
        experiment = {
            "first": unknown,
            "held_before_retry": held,
            "attempted_close": blocked,
            "retry": replay,
            "lookup": result,
            "closure": demo.review("A", "close"),
        }
    else:
        raise ValueError("unknown scenario")
    return {
        "scenario": name,
        "tenant": "acme",
        "policy": pack.spec(name),
        "digest": demo.policy.sha256,
        "experiment": experiment,
        "provider_records": len(demo.provider_log),
        "dispatches": demo.dispatches,
        "exposure": demo.ledger.exposure("acme", demo.policy.budget(pack.scope).bucket),
        "evidence": demo.evidence(),
    }


def isolated(name, spec=None, *, scenario="standard"):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "showcase.db"
        if scenario != "standard":
            if spec is not None:
                raise ValueError("fault demonstrations use the built-in policy")
            return recovery_case(path, name, scenario)
        return run_case(path, name, spec)
