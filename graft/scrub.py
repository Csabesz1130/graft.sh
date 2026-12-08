"""Local, pattern-based redaction of JSONL exports (`graft scrub`), before anything else reads them.

Every string value anywhere in each line's JSON is searched for: secrets and tokens (sk-..., Bearer ..., AWS access
key ids, GitHub and Slack tokens), email addresses, IBANs (with a valid check sum), payment card numbers (13 to 19
digits that pass the Luhn check, also when stored as a JSON number), US social security numbers (written
123-45-6789), IPv6 and IPv4 addresses and phone numbers (written with a leading + or with separators, as in
415-555-0100 or (415) 555-0100). A string that is itself JSON (a tool call's "arguments", a tool result) is decoded,
scrubbed and encoded again. A card or IBAN match that runs on into the digits or capitals after it (an expiry date,
a currency code) is cut back to its longest valid part ending at a space or dash.

Each distinct value becomes a stable placeholder: the same value gets the same placeholder everywhere in a run
(<EMAIL_1>, <EMAIL_2>, ...). With a salt the placeholder is a keyed hash of the value instead (<EMAIL_3fa94c1e>), so
it is the same across runs and files that use the same salt.

This is not a guarantee. Names, street addresses, dates of birth and anything written in free text that does not
have one of these shapes are not found, and a 13 to 19 digit number that passes the Luhn check by chance is redacted
as a card. Plain short numbers (order ids, amounts) are left alone, and so are OpenTelemetry span times and ids
(startTimeUnixNano, traceId, ... when they are numbers or hex). Original values are never printed.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
from collections.abc import Callable
from typing import Any

from graft.genome import jsonl_dumps, jsonl_lines

KINDS = ("SECRET", "EMAIL", "IBAN", "CARD", "SSN", "IPV6", "IPV4", "PHONE")


class ScrubError(ValueError):
    pass


TRIMMED = ("CARD", "IBAN")   # matches that are cut back to a valid prefix (see Scrubber._checked)


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _card(value: str) -> bool:
    digits = re.sub(r"[ -]", "", value)
    return 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn(digits)


def _iban(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    moved = compact[4:] + compact[:4]
    try:
        return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1
    except ValueError:
        return False


def _ssn(value: str) -> bool:
    area, group, serial = value.split("-")
    return area not in ("000", "666") and not area.startswith("9") and group != "00" and serial != "0000"


def _ipv6(value: str) -> bool:
    if value.count(":") < 2 or not re.search(r"\d", value):
        return False
    try:
        ipaddress.IPv6Address(value)
    except ValueError:
        return False
    return True


def _phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 8 <= len(digits) <= 15 if value.startswith("+") else 10 <= len(digits) <= 11


# (kind, pattern, extra check). Order matters: secrets and emails first, so their digits are not read as phones.
PATTERNS: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("SECRET", re.compile(r"\bsk-(?:[A-Za-z0-9]+-)*[A-Za-z0-9_\-]{16,}"), None),
    ("SECRET", re.compile(r"(?i)\bBearer\s+(?P<value>[A-Za-z0-9._~+/=\-]{16,})"), None),
    ("SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    ("SECRET", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}"), None),
    ("SECRET", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), None),
    # the lookbehind starts a match only at the start of a run, so a long run of word characters is not rescanned
    # from every position (which made scrubbing quadratic on hex blobs)
    ("EMAIL", re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+"
                         r"@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"), None),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b"), _iban),
    ("CARD", re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])"), _card),
    ("SSN", re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])"), _ssn),
    ("IPV6", re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])"), _ipv6),
    ("IPV4", re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
                        r"(?![\w]|\.\d)"), None),
    ("PHONE", re.compile(r"(?<![\w+])(?:\+\d{1,3}[ .\-]?(?:\(\d{1,4}\)[ .\-]?)?\d{1,4}(?:[ .\-]?\d{2,4}){1,4}"
                         r"|\(\d{3}\)[ .\-]?\d{3}[ .\-]\d{4}|\d{3}[.\-]\d{3}[.\-]\d{4})(?![\w])"), _phone),
]


# Keys whose value is a span's time or id in an OpenTelemetry export, never personal data. A 19-digit
# startTimeUnixNano passes the Luhn check about one time in ten; read as a card it would be replaced, and the
# importer, which orders spans by start time, would put that span last. A value under one of these keys is left
# alone when it is a number or a string of digits or hex (anything else, such as an email, is still scrubbed).
STRUCTURAL = frozenset({
    "startTimeUnixNano", "endTimeUnixNano", "timeUnixNano", "observedTimeUnixNano",
    "start_time_unix_nano", "end_time_unix_nano", "time_unix_nano", "observed_time_unix_nano",
    "start_time", "end_time", "startTime", "endTime",
    "traceId", "spanId", "parentSpanId", "trace_id", "span_id", "parent_span_id",
})
_STRUCTURAL_VALUE = re.compile(r"[0-9A-Fa-f]+(?:\.\d+)?")


def _structural(key: Any, item: Any) -> bool:
    if key not in STRUCTURAL:
        return False
    if isinstance(item, int | float) and not isinstance(item, bool):
        return True
    return isinstance(item, str) and _STRUCTURAL_VALUE.fullmatch(item) is not None


class Scrubber:
    """Replaces what it finds with placeholders and counts it. One instance per run keeps placeholders stable."""

    def __init__(self, salt: str | None = None):
        self.salt = salt
        self.names: dict[tuple[str, str], str] = {}
        self.found: dict[str, int] = {}       # replacements per kind
        self.distinct: dict[str, int] = {}    # distinct values per kind

    def _name(self, kind: str, value: str) -> str:
        if kind in ("CARD", "IBAN"):   # 4111 1111 1111 1111 and 4111111111111111 are the same card
            value = re.sub(r"[ -]", "", value).upper()
        key = (kind, value)
        if key not in self.names:
            self.distinct[kind] = self.distinct.get(kind, 0) + 1
            if self.salt is not None:
                tag = hmac.new(self.salt.encode("utf-8"), f"{kind}\0{value}".encode(), hashlib.sha256).hexdigest()[:8]
            else:
                tag = str(self.distinct[kind])
            self.names[key] = f"<{kind}_{tag}>"
        self.found[kind] = self.found.get(kind, 0) + 1
        return self.names[key]

    @staticmethod
    def _checked(kind: str, whole: str, check: Callable[[str], bool]) -> str | None:
        """The longest part of a match, from its start, that passes the check. A card or IBAN match can run on into
        the digits or capitals that follow it (an expiry date, a CVV, a currency code), so shorter prefixes that end
        at a space or dash are tried too."""
        if check(whole):
            return whole
        if kind in TRIMMED:
            for end in range(len(whole) - 1, 0, -1):
                if whole[end] in " -" and whole[end - 1] not in " -" and check(whole[:end]):
                    return whole[:end]
        return None

    def _sub(self, kind: str, pattern: re.Pattern[str], check: Callable[[str], bool] | None, value: str) -> str:
        out, done, at = [], 0, 0
        while at <= len(value):
            match = pattern.search(value, at)
            if match is None:
                break
            whole = match.group(0)
            if check is None:
                found = match.group("value") if "value" in pattern.groupindex else whole
                out += [value[done:match.start()], whole.replace(found, self._name(kind, found))]
                done = at = match.end() if match.end() > match.start() else match.start() + 1
                continue
            found = self._checked(kind, whole, check)
            if found is None:     # try again from the next position: a valid value may start later in the match
                at = match.start() + 1
                continue
            out += [value[done:match.start()], self._name(kind, found)]
            done = at = match.start() + len(found)
        out.append(value[done:])
        return "".join(out)

    def text(self, value: str) -> str:
        stripped = value.strip()
        if stripped[:1] in ("{", "[") and len(stripped) > 1:
            try:
                inner = json.loads(stripped)
            except json.JSONDecodeError:
                inner = None
            if isinstance(inner, dict | list):
                scrubbed = self.value(inner)
                return value if scrubbed == inner else json.dumps(scrubbed, ensure_ascii=False)
        for kind, pattern, check in PATTERNS:
            value = self._sub(kind, pattern, check, value)
        return value

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {key: item if _structural(key, item) else self.value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, int) and not isinstance(value, bool) and _card(str(abs(value))):
            return self._name("CARD", str(abs(value)))   # a card number stored as a JSON number
        return value

    def lines(self, text: str, where: str = "input") -> str:
        """A JSONL document, scrubbed line by line. Blank lines are kept; a line that is not JSON is an error
        that names the line, never its content."""
        out = []
        for number, line in enumerate(jsonl_lines(text), 1):
            if not line.strip():
                out.append(line)
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                raise ScrubError(f"{where}:{number}: not a JSON line; nothing was written") from None
            out.append(jsonl_dumps(self.value(row)))
        return "\n".join(out) + ("\n" if out else "")

    def summary(self) -> dict[str, Any]:
        return {"replaced": {k: self.found[k] for k in KINDS if k in self.found},
                "distinct": {k: self.distinct[k] for k in KINDS if k in self.distinct},
                "salted": self.salt is not None}
