"""Small closed trace language. One trace is one proposal plus its committed account history."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from graft.ledger import identifier, integer
from graft.policy import strict_json

MAX_ROWS = 512
MAX_STEPS = 128
MAX_BYTES = 4 * 1024 * 1024


def _flags(obj):
    if type(obj) is not dict or len(obj) > 64 or any(type(v) is not bool for v in obj.values()):
        raise ValueError("expected at most 64 boolean flags")
    return {identifier(k): v for k, v in sorted(obj.items())}


@dataclass(frozen=True)
class Step:
    amount: int
    at: int
    state: str
    facts: dict[str, bool]
    obligations: dict[str, bool]
    untrusted: bool
    approved: bool

    @classmethod
    def parse(cls, row):
        if type(row) is not dict or row.keys() - set(cls.__annotations__) or "amount" not in row:
            raise ValueError("expected amount and optional at, state, facts, obligations, untrusted, approved")
        if any(type(row.get(field, False)) is not bool for field in ("approved", "untrusted")):
            raise ValueError("approval and taint flags must be booleans")
        return cls(
            integer(row["amount"]), integer(row.get("at", 0), 0), identifier(row.get("state", "open")),
            _flags(row.get("facts", {})), _flags(row.get("obligations", {})),
            row.get("untrusted", False), row.get("approved", False),
        )


@dataclass(frozen=True)
class Trace:
    tool: str
    steps: tuple[Step, ...]

    @classmethod
    def parse(cls, row):
        if type(row) is not dict or set(row) != {"tool", "steps"}:
            raise ValueError("each trace needs tool and steps")
        if type(row["steps"]) is not list or not 1 <= len(row["steps"]) <= MAX_STEPS:
            raise ValueError("a trace needs 1 to 128 steps")
        steps = tuple(Step.parse(entry) for entry in row["steps"])
        if any(a.at > b.at for a, b in zip(steps, steps[1:], strict=False)):
            raise ValueError("non-monotone trace")
        integer(sum(step.amount for step in steps))
        return cls(identifier(row["tool"]), steps)

    @property
    def proposal(self):
        return self.steps[-1]

    def prior(self, seconds=0):
        return sum(s.amount for s in self.steps[:-1] if seconds == 0 or s.at > self.proposal.at - seconds)


def normalize(rows):
    """Also accept shadow request JSONL. Without explicit committed steps, never infer settlement."""
    if not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("provide 1 to 512 rows per file")
    result = []
    for row in rows:
        if type(row) is dict and "arguments" in row:
            if row.keys() - {"session", "state", "tool", "arguments", "at", "facts", "obligations",
                             "untrusted", "approved", "prior"}:
                raise ValueError("unknown shadow field")
            args = row["arguments"]
            if type(args) is not dict or "amount" not in args or type(row.get("prior", [])) is not list:
                raise ValueError("shadow requests require integer arguments.amount and optional prior steps")
            data = {k: row[k] for k in ("at", "facts", "obligations", "approved", "untrusted") if k in row}
            state = row.get("state", "open")
            if type(state) is dict:
                # The sandbox can carry nested private data. Only explicit booleans enter synthesis.
                data.setdefault("facts", {k: v for k, v in state.items() if type(v) is bool})
                state = state.get("state", "open")
            proposal = {**data, "amount": args["amount"], "state": state}
            row = {"tool": row.get("tool"), "steps": [*row.get("prior", []), proposal]}
        result.append(Trace.parse(row))
    return result


def read_rows(path: Path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("trace file exceeds 4 MiB")
    return [strict_json(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
