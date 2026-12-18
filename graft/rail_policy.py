"""Data formats and input validation shared by the runtime and optional compiler."""
from __future__ import annotations

import hashlib
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

LIMIT = 256 * 1024
FORMAT = "graft.billing-rails/2"
PRECONDITIONS = (
    "refund-window", "dispute", "overcharge", "cash-first", "whole-remedy", "downgrade", "cancellation",
)
CLOSURE = "outstanding-action"


class RailError(ValueError):
    """A rule or policy input cannot safely be interpreted."""


def read_text(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise RailError(f"{path} exceeds {LIMIT} bytes")
        return raw.decode("utf-8")
    except (OSError, UnicodeError) as err:
        raise RailError(f"cannot read {path}: {err}") from err


def parse_json(text: str) -> Any:
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise RailError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    def reject(value):
        raise RailError(f"invalid JSON number {value}")

    def number(token):
        # Refuse a hidden fractional cent that would disappear in float conversion.
        value = float(token)
        if not math.isfinite(value) or Decimal(token) != Decimal(str(value)):
            reject(token)
        return value

    try:
        result = json.loads(text, object_pairs_hook=unique, parse_constant=reject, parse_float=number)
        canonical(result)  # also rejects overflowing floats and unpaired surrogates
        return result
    except (ValueError, RecursionError, ArithmeticError) as err:
        raise RailError(f"invalid rails input: {err}") from err


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()
