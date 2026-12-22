"""Serialized tenant writes. Provider I/O is always outside the transaction."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from graft.guard import canonical, digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS graft_tenant (
 tenant TEXT PRIMARY KEY, tick BIGINT NOT NULL, seq BIGINT NOT NULL, head TEXT
);
CREATE TABLE IF NOT EXISTS graft_budget (
 tenant TEXT, bucket TEXT, unit TEXT NOT NULL, ceiling BIGINT NOT NULL, seconds BIGINT NOT NULL,
 revision BIGINT NOT NULL, PRIMARY KEY (tenant,bucket)
);
CREATE TABLE IF NOT EXISTS graft_tx (
 tenant TEXT, idem TEXT, tx TEXT NOT NULL, fingerprint TEXT NOT NULL,
 bucket TEXT NOT NULL, amount BIGINT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
 expires BIGINT NOT NULL, updated BIGINT NOT NULL, version BIGINT NOT NULL, context TEXT NOT NULL,
 proof TEXT, PRIMARY KEY (tenant,idem), UNIQUE (tenant,tx)
);
CREATE INDEX IF NOT EXISTS graft_exposure ON graft_tx(tenant,bucket,status,updated);
CREATE TABLE IF NOT EXISTS graft_event (
 tenant TEXT, seq BIGINT, tx TEXT NOT NULL, stamp BIGINT NOT NULL, status TEXT NOT NULL,
 reason TEXT NOT NULL, receipt TEXT, PRIMARY KEY (tenant,seq)
);
CREATE TABLE IF NOT EXISTS graft_fact (
 tenant TEXT, namespace TEXT, name TEXT, payload TEXT NOT NULL, PRIMARY KEY (tenant,namespace,name)
)
"""
# The HTTPS adapter allows up to 30 seconds for each network step, so one call can outlast 30 seconds.
IN_FLIGHT_SECONDS = 120
HELD = ("RESERVED", "DISPATCHED", "UNKNOWN", "RECONCILIATION_REQUIRED")
EDGES = {
    "PROPOSED": {"VALIDATED", "DENIED"},
    "VALIDATED": {"RESERVED"},
    "RESERVED": {"CANCELLED", "DISPATCHED", "EXPIRED"},
    "DISPATCHED": {"UNKNOWN", "CONFIRMED", "FAILED"},
    "UNKNOWN": {"RECONCILIATION_REQUIRED", "CONFIRMED", "FAILED"},
    "RECONCILIATION_REQUIRED": {"CONFIRMED", "FAILED"},
}


class Conflict(ValueError):
    """Reject stale decisions and changed idempotency bindings."""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,160}", value):
        raise ValueError("invalid identifier")
    return value


def integer(value, minimum=1):
    if type(value) is not int or not minimum <= value <= 10**15:
        raise ValueError("invalid integer")
    return value


@dataclass(frozen=True)
class Budget:
    bucket: str
    unit: str
    ceiling: int
    seconds: int = 0

    def __post_init__(self):
        identifier(self.bucket)
        identifier(self.unit)
        integer(self.ceiling)
        integer(self.seconds, 0)


@dataclass(frozen=True)
class Decision:
    tx: str
    status: str
    reason: str
    version: int
    replay: bool = False


class SQL:
    def __init__(self, connection, postgres):
        self.connection = connection
        self.postgres = postgres

    def run(self, statement, *params):
        if self.postgres:
            statement = statement.replace("?", "%s")
        return self.connection.execute(statement, params)

    def one(self, statement, *params):
        return self.run(statement, *params).fetchone()


class Database:
    """Supply a fresh DB-API connection per transaction, with dictionary rows."""

    def __init__(self, target, *, connect=None, create=True):
        self.target = str(target)
        self.postgres = self.target.startswith(("postgresql://", "postgres://"))
        if self.target in ("", ":memory:"):
            raise ValueError("a durable database is required")
        self.connect = connect or self._open
        self._file = None
        if not self.postgres and not connect:
            path = Path(self.target).absolute()
            if path.is_symlink():
                raise ValueError("refusing symlink to transaction database")
            if create:
                try:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            if not path.is_file():
                raise ValueError("regular transaction database required")
            self.target = str(path)
            self._file = path.stat()

    def _open(self) -> Any:
        if self.postgres:
            import psycopg
            from psycopg.rows import dict_row

            return psycopg.connect(self.target, row_factory=dict_row, connect_timeout=5)
        return self.sqlite_connection()

    def sqlite_connection(self, *, read_only=False) -> sqlite3.Connection:
        """Open the pinned file for transactions or as a read-only source for SQLite online backup."""
        path = Path(self.target)

        def check_identity():
            if self._file is None or not os.path.samestat(path.stat(follow_symlinks=False), self._file):
                raise Conflict("database identity changed")

        check_identity()
        # Neither mode can create a new ledger on reconnect. Check again before reading the opened database.
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=10)
        try:
            check_identity()
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            if read_only:
                return db
            if self._wal(db) != "wal":
                raise Conflict("SQLite WAL unavailable")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA foreign_keys=ON")
            return db
        except BaseException:
            db.close()
            raise

    @staticmethod
    def _wal(db):
        # SQLite does not wait for a lock when the mode changes, so workers starting on a new file would crash.
        deadline = time.monotonic() + 10
        while True:
            try:
                return db.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower()
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY or time.monotonic() > deadline:
                    raise
            time.sleep(0.02)

    @contextmanager
    def transaction(self):
        conn = self.connect()
        try:
            if not self.postgres:
                conn.execute("BEGIN IMMEDIATE")
            else:
                conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                conn.execute("SET LOCAL lock_timeout = '10s'")
                conn.execute("SET LOCAL synchronous_commit = on")
            yield SQL(conn, self.postgres)
            conn.commit()
        except BaseException:
            if not self.postgres or not conn.closed:
                try:
                    conn.rollback()
                except sqlite3.ProgrammingError:
                    pass  # The connection may already have been dropped.
            raise
        finally:
            conn.close()


class Ledger:
    """Trusted adapter API. Coordinate all participants through this ledger on one database."""

    def __init__(self, target, *, clock=None, signer=None, initialize=True):
        self.db = Database(target) if isinstance(target, (str, Path)) else target
        self.clock = clock
        self.signer = signer
        if not initialize:
            return
        with self.db.transaction() as sql:
            if sql.postgres:
                # Serialize first-time schema bootstrap across workers in this database.
                sql.run("SELECT pg_advisory_xact_lock(777343162)")
            for statement in SCHEMA.split(";"):
                sql.run(statement)

    @contextmanager
    def atomic(self, tenant):
        identifier(tenant)
        with self.db.transaction() as sql:
            sql.run("INSERT INTO graft_tenant VALUES (?,0,0,NULL) ON CONFLICT DO NOTHING", tenant)
            if sql.postgres:
                row = sql.one("SELECT tick FROM graft_tenant WHERE tenant=? FOR UPDATE", tenant)
            else:
                row = sql.one("SELECT tick FROM graft_tenant WHERE tenant=?", tenant)
            if self.clock:
                now = integer(self.clock(), 0)
            elif sql.postgres:
                now = sql.one("SELECT FLOOR(EXTRACT(EPOCH FROM clock_timestamp()))::bigint AS t")["t"]
            else:
                now = int(time.time())
            if now < row["tick"]:
                raise Conflict("database time regressed")
            sql.run("UPDATE graft_tenant SET tick=? WHERE tenant=?", now, tenant)
            for stale in sql.run(
                "SELECT * FROM graft_tx WHERE tenant=? AND status='RESERVED' AND expires<=?", tenant, now
            ).fetchall():
                self._move(sql, tenant, now, stale, "EXPIRED")
            yield sql, now

    @staticmethod
    def fact(sql, tenant, space, key, default=None):
        row = sql.one("SELECT payload FROM graft_fact WHERE tenant=? AND namespace=? AND name=?", tenant, space, key)
        return json.loads(row["payload"]) if row else default

    @staticmethod
    def put(sql, tenant, space, key, payload):
        sql.run(
            "INSERT INTO graft_fact VALUES (?,?,?,?) ON CONFLICT (tenant,namespace,name) "
            "DO UPDATE SET payload=excluded.payload",
            tenant,
            space,
            key,
            canonical(payload).decode(),
        )

    def _event(self, sql, tenant, now, tx, status, reason="", context=None, proof=None):
        row = sql.one("SELECT seq,head FROM graft_tenant WHERE tenant=?", tenant)
        seq, head = row["seq"] + 1, row["head"]
        receipt = None
        if status in {"DISPATCHED", "CONFIRMED", "FAILED", "UNKNOWN", "RECONCILIATION_REQUIRED"}:
            if context.get("signed") and not self.signer:
                raise Conflict("signing unavailable")
            if self.signer and context.get("signed"):
                authorization = self.fact(sql, tenant, "authorization", tx)
                if (status == "DISPATCHED") != (authorization is None):
                    raise Conflict("authorization chain missing or already present")
                bound = {**context, "authorization_sha256": authorization}
                inputs = (tenant, tx, seq, now, status, bound, head, proof)
                receipt = self.signer.issue(*inputs)
                self.signer.check_issued(receipt, *inputs)
                head = digest(receipt)
                if status == "DISPATCHED":
                    self.put(sql, tenant, "authorization", tx, head)
        sql.run(
            "INSERT INTO graft_event VALUES (?,?,?,?,?,?,?)",
            tenant,
            seq,
            tx,
            now,
            status,
            reason,
            canonical(receipt).decode() if receipt else None,
        )
        sql.run("UPDATE graft_tenant SET seq=?,head=? WHERE tenant=?", seq, head, tenant)

    @staticmethod
    def _used(sql, tenant, budget, now):
        row = sql.one(
            "SELECT COALESCE(SUM(amount),0) AS total FROM graft_tx WHERE tenant=? AND bucket=? AND "
            "(status IN ('RESERVED','DISPATCHED','UNKNOWN','RECONCILIATION_REQUIRED') OR "
            "(status='CONFIRMED' AND (?=0 OR updated>?)))",
            tenant,
            budget.bucket,
            budget.seconds,
            now - budget.seconds,
        )
        return int(row["total"])

    def exposure(self, tenant, bucket):
        with self.atomic(tenant) as (sql, now):
            row = sql.one("SELECT * FROM graft_budget WHERE tenant=? AND bucket=?", tenant, bucket)
            if not row:
                return {"used": 0, "revision": 0}
            budget = Budget(bucket, row["unit"], row["ceiling"], row["seconds"])
            return {"used": self._used(sql, tenant, budget, now), "revision": row["revision"]}

    def reserve(
        self,
        tenant,
        key,
        budget,
        amount,
        arguments,
        *,
        ttl=60,
        expected=None,
        context=None,
        validate=None,
        dispatch=False,
        on_reserved=None,
        authenticate=None,
        snapshot=None,
    ):
        identifier(key)
        integer(amount)
        integer(ttl)
        context = dict(context or {})
        context.update(arguments_sha256=digest(arguments), amount=amount, budget=asdict(budget))
        # A retry cannot rebind the same economic intent to another subject, action or amount.
        fingerprint = digest({k: v for k, v in context.items() if k not in ("agent", "session", "approver")})
        with self.atomic(tenant) as (sql, now):
            if authenticate:
                authenticate(sql, now)
            prior = sql.one("SELECT * FROM graft_tx WHERE tenant=? AND idem=?", tenant, key)
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise Conflict("idempotency key already bound")
                return Decision(prior["tx"], prior["status"], prior["reason"], prior["version"], True)
            sql.run(
                "INSERT INTO graft_budget VALUES (?,?,?,?,?,0) ON CONFLICT DO NOTHING",
                tenant,
                budget.bucket,
                budget.unit,
                budget.ceiling,
                budget.seconds,
            )
            row = sql.one("SELECT * FROM graft_budget WHERE tenant=? AND bucket=?", tenant, budget.bucket)
            if (row["unit"], row["ceiling"], row["seconds"]) != (budget.unit, budget.ceiling, budget.seconds):
                raise Conflict("budget changed without migration")
            if expected is not None and integer(expected, 0) != row["revision"]:
                raise Conflict("stale budget")
            tx = uuid.uuid4().hex
            self._event(sql, tenant, now, tx, "PROPOSED")
            used = self._used(sql, tenant, budget, now)
            context["used_before"] = used
            reason = validate(sql, now, used) if validate else ""
            if snapshot and not reason:
                extra = snapshot()
                if context.keys() & extra.keys():
                    raise Conflict("snapshot cannot overwrite bound intent")
                context.update(extra)
            if not reason and used + amount > budget.ceiling:
                reason = "cumulative_limit"
            status = "DENIED" if reason else "RESERVED"
            if not reason:
                self._event(sql, tenant, now, tx, "VALIDATED")
                sql.run(
                    "UPDATE graft_budget SET revision=revision+1 WHERE tenant=? AND bucket=?", tenant, budget.bucket
                )
            sql.run(
                "INSERT INTO graft_tx VALUES (?,?,?,?,?,?,?,?,?,?,1,?,NULL)",
                tenant,
                key,
                tx,
                fingerprint,
                budget.bucket,
                amount,
                status,
                reason or "",
                now + ttl,
                now,
                canonical(context).decode(),
            )
            self._event(sql, tenant, now, tx, status, reason or "")
            if not reason and on_reserved:
                on_reserved(sql, tx)
            if dispatch and not reason:
                return self._move(sql, tenant, now, self._get(sql, tenant, tx), "DISPATCHED")
            return Decision(tx, status, reason or "", 1)

    @staticmethod
    def _get(sql, tenant, tx):
        row = sql.one("SELECT * FROM graft_tx WHERE tenant=? AND tx=?", tenant, tx)
        if not row:
            raise Conflict("unknown transaction")
        return row

    @staticmethod
    def _proves(row, status, proof):
        return (
            type(proof) is dict
            and proof.get("transaction") == row["tx"]
            and type(proof.get("amount")) is int
            and proof["amount"] == row["amount"]
            and proof.get("outcome") == ("confirmed" if status == "CONFIRMED" else "not_applied")
            and (status != "FAILED" or proof.get("authoritative") is True)
            and isinstance(proof.get("reference"), str)
            and bool(proof["reference"].strip())
        )

    def _move(self, sql, tenant, now, row, status, proof=None):
        if status not in EDGES.get(row["status"], ()):
            raise Conflict("illegal transition")
        if status in ("CONFIRMED", "FAILED"):
            if not self._proves(row, status, proof):
                raise ValueError("matching authoritative provider evidence required")
        elif proof is not None:
            raise ValueError("unexpected proof on nonterminal edge")
        tx = row["tx"]
        version = row["version"] + 1
        hashed = digest(proof) if proof else None
        changed = sql.run(
            "UPDATE graft_tx SET status=?,updated=?,version=?,proof=? WHERE tenant=? AND tx=? AND version=?",
            status,
            now,
            version,
            hashed,
            tenant,
            tx,
            row["version"],
        )
        if changed.rowcount != 1:
            raise Conflict("concurrent update")
        sql.run("UPDATE graft_budget SET revision=revision+1 WHERE tenant=? AND bucket=?", tenant, row["bucket"])
        self._event(sql, tenant, now, tx, status, context=json.loads(row["context"]), proof=hashed)
        return Decision(tx, status, "", version)

    def transition(self, tenant, tx, status, *, expected, proof=None, on_change=None):
        """Trusted adapter only. A negative outcome needs authoritative non-execution evidence."""
        with self.atomic(tenant) as (sql, now):
            row = self._get(sql, tenant, tx)
            if row["status"] == "EXPIRED":
                return Decision(tx, "EXPIRED", "", row["version"], True)
            if not self._late(sql, tenant, now, row, proof):
                if row["version"] != integer(expected) or status == "EXPIRED":
                    raise Conflict("invalid version or explicit expiry")
                decision = self._move(sql, tenant, now, row, status, proof)
                if on_change:
                    on_change(sql, now, json.loads(row["context"]))
                return decision
        raise Conflict("confirmation after a recorded failure")

    def uncertain(self, tenant, tx, *, expected, on_change=None, proof=None):
        """Record a lost reply and enqueue a lookup in the same commit, retaining exposure.

        proof is a provider reply that was not good enough to settle. It matters only if it contradicts a failure.
        """
        with self.atomic(tenant) as (sql, now):
            row = self._get(sql, tenant, tx)
            if not self._late(sql, tenant, now, row, proof):
                if row["version"] != integer(expected) or row["status"] != "DISPATCHED":
                    raise Conflict("stale dispatch")
                decision = self._require_lookup(sql, tenant, now, row)
                if on_change:
                    on_change(sql, now, json.loads(row["context"]))
                return decision
        raise Conflict("confirmation after a recorded failure")

    def _late(self, sql, tenant, now, row, proof):
        """Keep a confirmation that contradicts FAILED. The caller must commit before it raises."""
        if row["status"] != "FAILED" or not self._proves(row, "CONFIRMED", proof):
            return False
        hashed = digest(proof)
        key = digest([row["tx"], hashed])
        if self.fact(sql, tenant, "conflict", key) is None:
            self._event(sql, tenant, now, row["tx"], "CONFLICT", "confirmed_after_failed")
            self.put(sql, tenant, "conflict", key, {
                "tx": row["tx"], "bucket": row["bucket"], "amount": row["amount"],
                "reference": proof["reference"][:160], "proof_sha256": hashed, "recorded": now,
            })
        return True

    def conflicts(self, tenant):
        """Payments the provider confirmed after this ledger recorded FAILED. The money moved and is not in exposure."""
        with self.atomic(tenant) as (sql, _):
            return self._conflicts(sql, tenant)

    @staticmethod
    def _conflicts(sql, tenant):
        rows = sql.run(
            "SELECT payload FROM graft_fact WHERE tenant=? AND namespace='conflict' ORDER BY name", tenant
        ).fetchall()
        return sorted((json.loads(row["payload"]) for row in rows), key=lambda row: row["recorded"])

    @staticmethod
    def _sent(sql, tenant, tx):
        """When the request was first sent, when it was last sent, and how often it was repeated."""
        row = sql.one("SELECT stamp FROM graft_event WHERE tenant=? AND tx=? AND status='DISPATCHED'", tenant, tx)
        again = Ledger.fact(sql, tenant, "resent", tx, {"last": row["stamp"], "times": 0})
        return row["stamp"], max(row["stamp"], again["last"]), again["times"]

    @staticmethod
    def _in_flight(sql, tenant, tx, now, min_age):
        """Whether the request may still reach the provider. Counted from the last send, not from the last status:
        a timeout marks the row for lookup within a second, while the request is still on its way."""
        return now - Ledger._sent(sql, tenant, tx)[1] < integer(min_age)

    def _require_lookup(self, sql, tenant, now, row):
        if row["status"] == "DISPATCHED":
            self._move(sql, tenant, now, row, "UNKNOWN")
            row = self._get(sql, tenant, row["tx"])
        return self._move(sql, tenant, now, row, "RECONCILIATION_REQUIRED")

    def recover(self, tenant, after=IN_FLIGHT_SECONDS):
        """Mark abandoned dispatches for lookup, never automatically send them again.

        Keep after above the longest provider call. Marking does not make a row older: reconcile counts its
        min_age from the send.
        """
        with self.atomic(tenant) as (sql, now):
            pending = sql.run(
                "SELECT * FROM graft_tx WHERE tenant=? AND status IN ('DISPATCHED','UNKNOWN') AND updated<=? "
                "ORDER BY updated,tx",
                tenant,
                now - integer(after),
            ).fetchall()
            return [self._require_lookup(sql, tenant, now, row) for row in pending]

    def history(self, tenant):
        with self.atomic(tenant) as (sql, _):
            rows = sql.run("SELECT * FROM graft_event WHERE tenant=? ORDER BY seq", tenant).fetchall()
            return [dict(row, receipt=json.loads(row["receipt"]) if row["receipt"] else None) for row in rows]
