"""Local, pattern-based redaction of JSONL exports (`graft scrub`), before anything else reads them.

Every string value anywhere in each line's JSON is searched for: secrets and tokens (sk-... API keys, Stripe
sk_live_/sk_test_/rk_live_/rk_test_ keys and whsec_ webhook secrets, Hugging Face hf_ tokens, Google AIza keys, ya29.
tokens and GOCSPX- client secrets, JWTs, Bearer tokens, HTTP Basic credentials after "Basic", PEM private key blocks,
AWS access key ids and a 40-character secret access key written next to one, GitHub, GitLab, npm, PyPI, Slack and
SendGrid tokens, Slack webhook URLs, Cookie headers, the password in scheme://user:password@host, and the value after
a name that ends in password, secret, token, api_key and the like followed by = or :), email addresses, IBANs (with
a valid check sum), payment card numbers (13 to 19 digits that pass the Luhn check, also when stored as a JSON
number), US social security numbers (written 123-45-6789), IPv6 and IPv4 addresses and phone numbers (written with
a leading + or with separators, as in 415-555-0100 or (415) 555-0100). A string that is itself JSON (a tool call's
"arguments", a tool result) is decoded, scrubbed and encoded again. In a JSON object, every string and number under a
key with one of those names (api_key, dbPassword, AWS_SECRET_ACCESS_KEY, authorization, ...) is replaced as a whole, and
so is the value in {"key": "api_key", "value": ...}. The JSON schema of a parameter with such a name is kept. A
card or IBAN match that runs on into the digits or capitals after it (an expiry date, a currency code) is cut back
to its longest valid part ending at a space or dash.

Each distinct value becomes a stable placeholder: the same value gets the same placeholder everywhere in a run
(<EMAIL_1>, <EMAIL_2>, ...). With a salt the placeholder is a keyed hash of the value instead
(<EMAIL_3fa94c1e5b7d2088>), so it is the same across runs and files that use the same salt.

This is not a guarantee. Secrets of other shapes (a bare 40-character AWS secret with no key id or name next to
it, a password in free text) are not found. Names, street addresses, dates of birth and anything written in free
text that does not have one of these shapes are not found, and a 13 to 19 digit number that passes the Luhn check
by chance is redacted as a card. Plain short numbers (order ids, amounts) are left alone, and so are OpenTelemetry
span times and ids (startTimeUnixNano, traceId, ... when they are numbers or hex). Original values are never
printed.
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


def _basic(value: str) -> bool:
    """HTTP Basic credentials: base64 of printable "user:password" (so "Basic subscription" is left alone)."""
    import base64
    import binascii
    try:
        decoded = base64.b64decode(value + "=" * (-len(value) % 4), validate=True).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    return ":" in decoded and decoded.isprintable()


def _aws_secret(value: str) -> bool:
    return (any(c.islower() for c in value) and any(c.isupper() for c in value)
            and any(c.isdigit() or c in "/+" for c in value))


# The names of fields that hold a secret, in key=value text and as JSON object keys. A name is split into its words
# first (dbPassword, AWS_SECRET_ACCESS_KEY, x-auth-token) and joined with "_", so one pattern covers every style. The
# secret word must end the name, but for a few words that say which one or in what form: api_key_id, token_type and
# secret_question hold no secret.
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_SECRET_NAME = re.compile(
    r"(?:\w*_)?(?:[a-z]*(?:password|passwd|passphrase|passcode|pwd|secret|token|cookie|credential|apikey|accesskey|"
    r"secretkey|privatekey)s?|(?:api|access|secret|private|signing|encryption)_keys?|bearer|jwt|authorization)"
    r"(?:_(?:key|value|hash|string|header|raw|old|new|current|confirm|confirmation|base|prod|production|dev|staging|"
    r"test|live|\d+))*")
# markers in a model's vocabulary, not credentials: eos_token, pad_token
_MARKER = re.compile(r"(?:\w*_)?(?:eos|bos|pad|unk|sep|cls|mask|stop|image|special)_tokens?")
# with one of these, or in the plural, a "token" name that holds a number is a count: max_tokens, cost_per_token
_COUNTERS = {"max", "min", "per", "num", "n", "count", "total", "prompt", "completion", "input", "output", "cached",
             "reasoning", "usage", "tokens"}
# 4096, 1,200, 4k, 1e-06, and in text also 4096), 12/..., 4000ms: a number that does not run on into more characters
_COUNT = re.compile(r"[~$\u20ac]?(?=[.,_]*\d)[\d.,_]+(?:e[+-]?\d+)?k?(?![A-Za-z0-9_\-]{4})", re.IGNORECASE)
_NO_COUNT = ("unlimited", "auto", "default", "max", "inf", "infinity")
_PLACEHOLDER = re.compile(r"<[A-Z0-9]+_[0-9a-f]+>")


def _secret_name(name: str) -> bool:
    joined = "_".join(_WORDS.findall(name)).lower()
    return _SECRET_NAME.fullmatch(joined) is not None and _MARKER.fullmatch(joined) is None


def _counter(name: str) -> bool:
    words = {word.lower() for word in _WORDS.findall(name)}
    return bool(words & {"token", "tokens"} and words & _COUNTERS)


# a name, its closing quote (escaped in JSON inside a string) and = or :, up to where the value starts
_NAMED = re.compile(r"(?<![A-Za-z0-9_\-])(?P<name>[A-Za-z0-9_\-]{2,200})(?P<sign>\\*[\"'`]?\s*(?:=>|:=|[:=])\s*)")
# A quoted value goes to the same quote again, spaces and commas included, or to the end of the line without one
_QUOTED = re.compile(r"(?P<quote>\\*[\"'`])(?:(?P<value>[^\r\n]*?)(?<!\\)(?P=quote)|(?P<rest>[^\r\n]+))")
# A bare value ends at whitespace or a quote. A comma, ";" or "&" ends it only before a space or the next name=
_BARE = re.compile(r"(?:[^\s\"'`,;&<>]|[,;&](?![\w.\-]{1,64}\s*[=:])(?=[^\s\"'`,;&<>])){4,}")
_NO_VALUE = ("true", "false", "null", "none")
_CLOSES = {")": "(", "]": "[", "}": "{"}
_PLAIN_WORDS = re.compile(r"[A-Za-z][a-z]*(?:[-'/][A-Z]?[a-z]*)*|[A-Z]+")


def _unwrapped(value: str) -> str:
    """The value without closing brackets that belong to the text around it: login(password=...), {'token': ...}."""
    extra = {close: value.count(close) - value.count(open_) for close, open_ in _CLOSES.items()}
    end = len(value)
    while end and extra.get(value[end - 1], 0) > 0:
        extra[value[end - 1]] -= 1
        end -= 1
    return value[:end]


def _prose(name: str, sign: str, value: str, quoted: bool) -> bool:
    """Whether "token: expired" or "Unexpected token: '}'" is a sentence rather than a secret. Only these two names
    are common in one, and only before a colon and a space."""
    if name.lower() not in ("token", "cookie") or not re.fullmatch(r":\s+", sign):
        return False
    if quoted:
        return not any(c.isalnum() for c in value)
    word = value.rstrip(".,:;!?")
    return len(word) < 8 or _PLAIN_WORDS.fullmatch(word) is not None


# Letters of most scripts, and the accents and vowel signs that \w leaves out: jörg@, kovács.ágnes@, a@exämple.com.
# Chinese, Japanese, Korean, Thai and Lao put no space between a sentence and an address, so an address without their
# letters is looked for first.
_UNSPACED = r"[\u0e00-\u0eff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uff00-\uffef]"
_MARKS = (r"\u0300-\u036f\u0591-\u05bd\u05bf-\u05c2\u05c4-\u05c7\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed"
          r"\u0900-\u0963\u0966-\u0df3\u0e01-\u0e3a\u0e40-\u0e4e\u0e80-\u0ece\u0f71-\u0f84\u1000-\u1049\u1050-\u109d"
          r"\u0711-\u07f3\u1780-\u17d3\u200c\u200d")


def _email(skip: str = "") -> re.Pattern[str]:
    def one(extra: str) -> str:
        return rf"(?:{skip}[\w{_MARKS}{extra}])"
    # A match starts only at the start of a run, so a long run of word characters is not rescanned from every position
    # (which made scrubbing quadratic on hex blobs)
    start = rf"(?<![\w{_MARKS}.%+\-])" + (rf"|(?<={_UNSPACED})" if skip else "")
    tld = rf"(?:xn--[A-Za-z0-9\-]+|(?:(?![\d_]){one('')}){{2,}})"
    return re.compile(rf"(?:{start}){one('.%+-')}+@{one('-')}+(?:\.{one('-')}+)*\.{tld}")


# (kind, pattern, extra check). Order matters: secrets and emails first, so their digits are not read as phones.
PATTERNS: list[tuple[str, re.Pattern[str], Callable[[str], bool] | None]] = [
    ("SECRET", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]*?"
                          r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----"), None),
    ("SECRET", re.compile(r"\bsk-(?:[A-Za-z0-9]+-)*[A-Za-z0-9_\-]{16,}"), None),
    ("SECRET", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}|\bwhsec_[A-Za-z0-9]{16,}"), None),
    ("SECRET", re.compile(r"\bhf_[A-Za-z0-9]{30,}"), None),
    ("SECRET", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])"), None),
    ("SECRET", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"), None),
    ("SECRET", re.compile(r"(?i)\bBearer\s+(?P<value>[A-Za-z0-9._~+/=\-]{16,})"), None),
    ("SECRET", re.compile(r"(?i)\bBasic\s+(?P<value>[A-Za-z0-9+/]{6,}={0,2})(?![A-Za-z0-9+/=])"), _basic),
    # an AWS secret access key next to its key id (before the key id itself is replaced)
    ("SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}[\s:,;|/\"']+(?P<value>[A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])"),
     _aws_secret),
    ("SECRET", re.compile(r"(?i)\baws_?secret_?access_?key[\"']?\s*[:=]\s*[\"']?(?P<value>[A-Za-z0-9/+]{40})"
                          r"(?![A-Za-z0-9/+=])"), None),
    ("SECRET", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), None),
    # a whole Cookie or Set-Cookie header, then the password in scheme://user:password@host (not a port)
    ("SECRET", re.compile(r"(?i)(?<![A-Za-z0-9_\-])(?:set-)?cookie:\s*(?P<value>[^\s=;:\"'<>]{1,256}=[^\r\n\"']+)"),
     None),
    ("SECRET", re.compile(r"(?i)(?<![a-z0-9+.\-])[a-z][a-z0-9+.\-]{1,30}://[^\s/:@\"'<>]{0,200}:"
                          r"(?P<value>[^\s/\"'<>]{1,500}|(?!\d{1,5}/)[^\s\"'<>]{1,500}?)@"), None),
    # the value after a secret's name: api_key=..., "password": "...", client_secret: ... (see Scrubber._named)
    ("SECRET", _NAMED, None),
    ("SECRET", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}"), None),
    ("SECRET", re.compile(r"\bgl(?:pat|dt|rt)-[A-Za-z0-9_\-]{16,}|\bnpm_[A-Za-z0-9]{30,}|\bpypi-[A-Za-z0-9_\-]{32,}"),
     None),
    ("SECRET", re.compile(r"\b(?:xox[abeposr]|xapp)-[A-Za-z0-9-]{10,}"), None),
    ("SECRET", re.compile(r"(?i)\bhooks\.slack\.com/(?:services|workflows|triggers)/(?P<value>[A-Za-z0-9/_\-]{10,})"),
     None),
    ("SECRET", re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}|\bGOCSPX-[A-Za-z0-9_\-]{20,}"), None),
    ("SECRET", re.compile(r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"), None),
    ("EMAIL", _email(f"(?!{_UNSPACED})"), None),
    ("EMAIL", _email(), None),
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


def _secret_key(key: Any, item: Any) -> bool:
    """Whether a key names a secret (api_key, dbPassword, ...), so that everything below it goes. A count of tokens
    is not one: max_tokens is kept when it holds a number, and redacted when it holds text."""
    return isinstance(key, str) and _secret_name(key) and not (_counter(key) and _all_numbers(item))


def _all_numbers(item: Any) -> bool:
    if isinstance(item, dict | list):
        return all(_all_numbers(part) for part in (item.values() if isinstance(item, dict) else item))
    return item is None or isinstance(item, int | float) or (isinstance(item, str) and _count(item) == len(item))


def _count(value: str) -> int:
    """The length of the count a value starts with, 0 when it is not one."""
    if (match := _COUNT.match(value)) is not None:
        return match.end()
    return len(value) if value.rstrip(".)]}").lower() in _NO_COUNT else 0


# The JSON schema of a parameter called password says nothing secret. What a schema can hold of the value itself
# (default, const, examples) and any word not listed here is still treated as the secret.
_SCHEMA_WORDS = frozenset(
    "type format title description enum items prefixItems properties patternProperties additionalProperties required "
    "anyOf oneOf allOf not nullable pattern minLength maxLength minimum maximum exclusiveMinimum exclusiveMaximum "
    "multipleOf minItems maxItems uniqueItems readOnly writeOnly deprecated strict $ref $defs $id $schema $comment "
    "definitions".split())
_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "array", "object", "null"}


def _schema(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    kinds = item.get("type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if "type" in item:
        return all(isinstance(kind, str) and kind.lower() in _SCHEMA_TYPES for kind in kinds)
    return bool(item.keys() & {"$ref", "anyOf", "oneOf", "allOf", "enum", "description"})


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
                tag = hmac.new(self.salt.encode("utf-8"), f"{kind}\0{value}".encode(), hashlib.sha256)
                tag = tag.hexdigest()[:16]     # 64 bits: at 32, two of 80,000 people shared a placeholder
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
            if check is None or "value" in pattern.groupindex:
                found = match.group("value") if "value" in pattern.groupindex else whole
                if check is not None and not check(found):
                    at = match.start() + 1
                    continue
                start, end = match.span("value") if "value" in pattern.groupindex else match.span()
                out += [value[done:start], self._name(kind, found), value[end:match.end()]]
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

    def _named(self, text: str) -> str:
        """Replace the value after each secret's name. The name is judged first, so the value of any other name is
        searched for names of its own (config: password=...)."""
        out, done, at = [], 0, 0
        while (match := _NAMED.search(text, at)) is not None:
            at, name = match.end(), match.group("name")
            words = _WORDS.findall(name)
            # In running text "tokens:" is mostly a count, and "Authorization: Bearer ..." has its own patterns.
            if not _secret_name(name) or name.lower() == "tokens" or words[-1].lower() in ("authorization", "bearer"):
                continue
            quoted = _QUOTED.match(text, at)
            found = quoted or _BARE.match(text, at)
            if not found:
                continue
            group = 0 if not quoted else "value" if quoted.group("value") is not None else "rest"
            value = found.group(group)
            at = found.end()
            start, end = found.span(group)
            if _counter(name) and (length := _count(value)):
                at = start + length     # what follows the number may hold a name of its own
                continue
            if not quoted:
                value = _unwrapped(value)
                end = start + len(value)
            if (not value.strip() or _PLACEHOLDER.fullmatch(value) or value.rstrip(".)!?").lower() in _NO_VALUE
                    or _prose(name, match.group("sign"), value, bool(quoted))):
                continue
            out += [text[done:start], self._name("SECRET", value)]
            done = end
        out.append(text[done:])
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
            value = self._named(value) if pattern is _NAMED else self._sub(kind, pattern, check, value)
        return value

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            name = value.get("key", value.get("name"))
            if "value" in value and "description" not in value and _secret_key(name, value["value"]):
                # {"key": "api_key", "value": ...}: a header list, or an OpenTelemetry attribute
                return {key: self._secret(item) if key == "value" else self.value(item) for key, item in value.items()}
            # In an answer's logprobs, "token" is a piece of the text the model wrote
            return {key: self.value(item) if key == "token" and "logprob" in value else self._item(key, item)
                    for key, item in value.items()}
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, int) and not isinstance(value, bool) and _card(str(abs(value))):
            return self._name("CARD", str(abs(value)))   # a card number stored as a JSON number
        return value

    def _item(self, key: Any, item: Any) -> Any:
        if _structural(key, item):
            return item
        if not _secret_key(key, item):
            return self.value(item)
        if _schema(item):
            return {word: self._item(word if word in _SCHEMA_WORDS else key, part) for word, part in item.items()}
        if isinstance(item, dict) and key.lower().endswith("authorization"):
            return self.value(item)     # a payment's authorization record, not a header
        if key == "tokens" and isinstance(item, list) and all(isinstance(part, str) for part in item):
            # Pieces of text from a tokenizer. A real token is one long run with digits in it.
            return [self._secret(part) if re.fullmatch(r"(?=\D*\d)[^\s]{16,}", part) else self.text(part)
                    for part in item]
        return self._secret(item)

    def _secret(self, item: Any) -> Any:
        """Everything below a secret's key, with the shape kept: every string and number, not true, false or null."""
        if isinstance(item, dict):
            return {key: self._secret(part) for key, part in item.items()}
        if isinstance(item, list):
            return [self._secret(part) for part in item]
        if item is None or isinstance(item, bool) or (isinstance(item, str) and (
                not item.strip() or _PLACEHOLDER.fullmatch(item))):
            return item
        return self._name("SECRET", str(item))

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
