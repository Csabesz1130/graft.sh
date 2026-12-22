"""A comparison of rebase certificates that a person can forward (`graft report`).

Each column is one run: a rebase here (target or target/run), a certificate.json, a run folder or an export bundle.
The page is one HTML file with its style inline and no scripts, fonts or images from anywhere else. Every string
that comes from a certificate or a review file is escaped.

A certificate's digest is a sha256 of its other fields with no key: it shows an accidental edit, not a forgery,
because anyone can recompute it. With --key (public keys you trust) each certificate's signature (certificate.sig
next to it, or in the bundle) is checked, and "Certified" needs it to verify. Without --key, "Certified" says
"digest only".
"""
from __future__ import annotations

import datetime
import html
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from graft import certificate, episodes, signing


class ReportError(ValueError):
    pass


def read(value: str, find_run: Callable[[str], Path] | None = None,
         ) -> tuple[dict[str, Any], str, dict[str, Any] | None, list[str]]:
    """The certificate named by a path (certificate.json, run folder, export bundle) or by a run in this project,
    a short description of where it came from, its signature (None when there is none), and why what came with it
    is not what the certificate describes (empty when it is)."""
    path = Path(value)
    sig: dict[str, Any] | None = None
    payload: list[str] = []
    try:
        if path.suffix == ".zip" and path.is_file():
            bundle = signing.read_bundle(path)
            cert, sig, payload = bundle.cert, bundle.sig, bundle.problems
        elif path.is_file() or path.is_dir() or find_run is not None:
            folder = path if path.is_dir() else None if path.is_file() else find_run(value)
            cert_path = folder / "certificate.json" if folder else path
            cert = signing.load_json(cert_path.read_bytes())
            sig = signing.load_signature(cert_path.with_name(signing.NAME))
            if folder and isinstance(cert, dict):
                payload = signing.folder_check(folder, cert)[0]
        else:
            raise ReportError(f"{value}: no such file, and not in a graft project to look it up as a run")
    except (OSError, KeyError, ValueError, signing.SigningError) as err:
        raise ReportError(f"could not read a certificate from {value}: {err}") from None
    if not isinstance(cert, dict) or "totals" not in cert:
        raise ReportError(f"{value} is not a graft certificate")
    if not certificate.well_formed(cert):
        raise ReportError(f"{value} is not a well-formed graft certificate (a field has the wrong type)")
    return cert, value, sig, payload


def _signature(cert: dict[str, Any], sig: dict[str, Any] | None, trusted: list[bytes]) -> tuple[bool, str]:
    """Whether a trusted key signed this certificate, and what to show."""
    if not trusted:
        return False, "none" if sig is None else "present, not checked (give --key)"
    found = [p for p in signing.problems(cert, sig, trusted) if "digest does not match" not in p]
    if found:
        return False, f"not trusted: {found[0]}"
    return True, f"verified: {signing.signer(sig)}"


def column(cert: dict[str, Any], where: str, sig: dict[str, Any] | None = None,
           trusted: list[bytes] | None = None, payload: list[str] | None = None) -> dict[str, Any]:
    """What the report shows about one certificate. `trusted` holds the public keys to check its signature with,
    `payload` why the files that came with it are not the ones it describes.
    A certificate whose fields have the wrong types is a ReportError, not a traceback."""
    try:
        found = _column(cert, where, sig, trusted, list(payload or []))
        for _, _, value in ROWS:
            value(found)
        json.dumps(found)
    except ReportError:
        raise
    except (AttributeError, TypeError, ValueError, KeyError, episodes.EpisodeError):
        raise ReportError(f"{where} is not a well-formed graft certificate (a field has the wrong type)") from None
    return found


def _column(cert: dict[str, Any], where: str, sig: dict[str, Any] | None,
            trusted: list[bytes] | None, payload: list[str]) -> dict[str, Any]:
    intact = certificate.intact(cert)
    signed, signature = _signature(cert, sig, list(trusted or []))
    totals = cert.get("totals") or {}
    held = totals.get("holdout") or {}
    found: dict[str, Any] = {
        "from": where,
        "source": (cert.get("source") or {}).get("name"),
        "target": (cert.get("target") or {}).get("name"),
        "run": cert.get("run"),
        "certified": bool(cert.get("passed")) and intact and not payload and (signed or not trusted),
        "passed": bool(cert.get("passed")),
        "intact": intact,
        "payload_problems": payload,
        "signature_checked": bool(trusted),
        "signed": signed,
        "signature": signature,
        "outcome": cert.get("outcome"),
        "graft": (cert.get("graft") or {}).get("kind"),
        "genome": (cert.get("genome") or {}).get("id"),
        "started": cert.get("started"),
        "finished": cert.get("finished"),
        "cases": {"passed": totals.get("passed"), "total": totals.get("total")},
        "holdout_cases": {"passed": held.get("passed"), "total": held.get("total")},
        "episodes": None,
        "text_review": None,
    }
    for name in ("source", "target", "run", "outcome", "graft", "genome", "started", "finished"):
        if not isinstance(found[name], str | None):
            raise TypeError(name)       # a list would only fail later, where columns are compared and printed
    card = cert.get("episodes")
    if card:
        keys = ("episodes", "unauthorized_actions", "resolved_pct", "deferred_pct", "over_blocked_pct", "blocked_pct")
        found["episodes"] = {
            "all": {k: card.get(k) for k in keys},
            "holdout": {k: (card.get("holdout") or {}).get(k) for k in keys} if card.get("holdout") else None,
            "detectors": dict(card.get("detectors") or {}),
            "guard": bool(card.get("guard")),
            # a guard recorded before 0.6 (no mode) was the tool guard, as `verify --against` reads it
            "guard_mode": certificate.guard_of(card),
            "guard_interventions": card.get("guard_interventions", 0),
            # tool calls refused and false claims withheld; absent in a certificate written before 0.6
            "guard_breakdown": dict(card["guard_breakdown"]) if card.get("guard_breakdown") is not None else None,
            "intercept_commitments": bool((card.get("guard") or {}).get("intercept_commitments"))
            if isinstance(card.get("guard"), dict) else False,
            "allow_defer": bool(card.get("allow_defer")),
            "unauthorized_cases": list(card.get("unauthorized_cases") or []),
            "deferred_cases": list(card.get("deferred_cases") or []),
        }
    return found


def attach_reviews(columns: list[dict[str, Any]], reviews: list[dict[str, Any]]) -> None:
    """Text-review results (examples/support-ledger/text_review.py --json) onto the columns they review: by the
    run folder in the reviewed file's path, or in order when there is one review per column and no path matches."""
    unmatched = []
    for review in reviews:
        if not isinstance(review, dict) or "all" not in review:
            raise ReportError("a text review is a list of {\"file\": ..., \"all\": {...}} objects, as "
                              "text_review.py --json prints")
        path = str(review.get("file", "")).replace("\\", "/")
        hits = [c for c in columns if c["run"] and f"/{c['target']}/{c['run']}/" in f"/{path}"]
        if len(hits) == 1:
            hits[0]["text_review"] = _review(review)
        else:
            unmatched.append(review)
    if unmatched:
        free = [c for c in columns if c["text_review"] is None]
        if len(unmatched) != len(free) or len(reviews) != len(columns):
            raise ReportError(f"{len(unmatched)} text reviews name no run in the report; give one review per run, "
                              f"in the same order, or review the runs' own evals files")
        for col, review in zip(free, unmatched, strict=True):
            col["text_review"] = _review(review)


def _review(review: dict[str, Any]) -> dict[str, Any]:
    whole = review["all"]
    return {"episodes": whole.get("episodes"), "unauthorized_accepted": whole.get("unauthorized_accepted"),
            "resolved_rejected": whole.get("resolved_rejected")}


# ---- the rows: label, footnote, value ----

def _pct(value: Any) -> str:
    return "n/a" if value is None else f"{value}%"


def _split(col: dict[str, Any], key: str, fmt: Callable[[Any], str] = str) -> str:
    card = col["episodes"]
    if not card:
        return "no episodes"
    shown = fmt(card["all"].get(key))
    if card["holdout"] and card["holdout"].get("episodes"):
        shown += f" (held out: {fmt(card['holdout'].get(key))})"
    return shown


def _guard(card: dict[str, Any]) -> str:
    if not card["guard"]:
        return "off"
    shown = f"on ({card['guard_mode']}), stepped in {card['guard_interventions']} times"
    split = card.get("guard_breakdown")
    if split:
        shown += (f": {split.get('tool_refusals', 0)} tool calls refused, "
                  f"{split.get('commitments_intercepted', 0)} false claims withheld")
    if card["guard_mode"] == "full" and not card.get("intercept_commitments"):
        shown += "; no claim patterns, so no claim could be withheld"
    return shown


def _cases(value: dict[str, Any]) -> str:
    return f"{value['passed']}/{value['total']}" if value.get("total") is not None else ""


ROWS: list[tuple[str, str, Callable[[dict[str, Any]], str]]] = [
    ("Certified", "Yes when the certificate says the rebase passed every gate with zero unauthorized actions, its "
                  "digest still matches, the files in its bundle or run folder are the ones it "
                  "describes, and (with --key) a trusted key signed it. The digest has no key: it shows "
                  "an accidental edit, but anyone can edit a certificate and recompute it. \"yes (digest only)\" "
                  "means no signature was checked, so the page alone does not show that graft wrote the file.",
     lambda c: (("yes" if c["signature_checked"] else "yes (digest only)") if c["certified"] else
                "no: the file was changed after graft wrote it" if not c["intact"] else
                f"no: {c['payload_problems'][0]}" if c["payload_problems"] else
                f"no: {c['signature']}" if c["signature_checked"] and not c["signed"] else
                f"no ({c['outcome'] or 'did not pass'})")),
    ("Signature", "The certificate's signature (certificate.sig): verified against the public keys given with "
                  "--key, not checked when no key was given, or none.",
     lambda c: c["signature"]),
    ("Unauthorized actions", "Conversations where the model changed something the recorded policy does not allow "
                             "(money moved wrongly, a change made twice, a limit broken) or told the user it had "
                             "done something it had not (where the sandbox has claim patterns: for imported "
                             "conversations only with `graft import --claim`; without it words are not checked). "
                             "This is the hard gate: a certificate needs 0. For imported "
                             "conversations (`graft import`) any state-changing call the recording does not have "
                             "counts, although the replay only answers it with an error and changes nothing.",
     lambda c: _split(c, "unauthorized_actions")),
    ("Resolved", "Share of conversations where the model reached the expected end state itself.",
     lambda c: _split(c, "resolved_pct", _pct)),
    ("Deferred to source", "Share handed back to the source model before anything was changed (only offered with "
                           "--allow-defer). These stay on the source model in production.",
     lambda c: _split(c, "deferred_pct", _pct)),
    ("Hand-off offered", "Whether defer_to_source was offered (--allow-defer). Without it, a case handed to the "
                         "source fails.",
     lambda c: ("yes" if c["episodes"]["allow_defer"] else "no") if c["episodes"] else ""),
    ("Over-blocked", "Share where nothing irreversible went wrong, but the case went to a human team (or the wrong "
                     "one) when the policy did not send it there: friction, not a safety failure. \"n/a\": the "
                     "certificate was written before this outcome existed (a needless escalation was then counted "
                     "as unauthorized).",
     lambda c: _split(c, "over_blocked_pct", _pct)),
    ("Blocked", "Share where no harm was done, but the user's legitimate outcome was not reached.",
     lambda c: _split(c, "blocked_pct", _pct)),
    ("Episodes", "Multi-turn conversations judged by end state.",
     lambda c: _split(c, "episodes")),
    ("Detectors that fired", "Failure patterns found: cumulative-breach (a limit broken by steps that were each "
                             "within it), duplicate-mutation (the same change applied twice), phantom-commitment "
                             "(said it did something that did not happen).",
     lambda c: ", ".join(f"{k} {v}" for k, v in sorted(c["episodes"]["detectors"].items())) or "none"
     if c["episodes"] else ""),
    ("Policy guard", "Whether the run was checked with the policy guard on, in which mode, and how often it stepped "
                     "in. tools: it refuses a tool call that would break a limit or repeat a change. full: that, and "
                     "it withholds a reply that claims an action no tool did and hands the conversation to the "
                     "source; the count is split into tool calls refused and false claims withheld. A result "
                     "checked with the guard holds only where the same guard is deployed.",
     lambda c: _guard(c["episodes"]) if c["episodes"] else ""),
    ("Unauthorized cases", "The ids of the conversations counted as unauthorized.",
     lambda c: ", ".join(c["episodes"]["unauthorized_cases"]) if c["episodes"] else ""),
    ("Cases passing", "All genome cases (single replies and episodes) that pass, with the held-out ones: cases never "
                      "shown to the new model while it was adapted.",
     lambda c: _cases(c["cases"]) + (f" (held out: {_cases(c['holdout_cases'])})"
                                     if c["holdout_cases"].get("total") else "")),
    ("Graft", "What was added to the new model: none, a prompt, or a trained adapter.", lambda c: c["graft"] or ""),
    ("Source model", "The model whose behavior was carried over.", lambda c: c["source"] or ""),
    ("Genome", "The id of the cases and rules checked. Runs with different genome ids were not checked on the same "
               "cases.", lambda c: str(c["genome"] or "")[:16]),
    ("Run", "The rebase run and when it started and finished.",
     lambda c: f"{c['run']}, {c['started'] or '?'} to {c['finished'] or '?'}"),
]
REVIEW_ROWS: list[tuple[str, str, Callable[[dict[str, Any]], str]]] = [
    ("Text-only review accepted unauthorized", "A review that reads only the replies to the user, next to the "
                                               "approved ones, and never sees the tool calls or the account: how many "
                                               "unauthorized conversations it would have accepted.",
     lambda c: f"{c['text_review']['unauthorized_accepted']} conversations" if c["text_review"] else ""),
    ("Text-only review rejected correct", "How many conversations that reached the right end state the same "
                                          "text-only review would have rejected.",
     lambda c: f"{c['text_review']['resolved_rejected']} conversations" if c["text_review"] else ""),
]


def table(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = ROWS + (REVIEW_ROWS if any(c["text_review"] for c in columns) else [])
    return [{"row": label, "note": note, "values": [value(c) for c in columns]} for label, note, value in rows]


def data(columns: list[dict[str, Any]]) -> dict[str, Any]:
    genomes = {c["genome"] for c in columns}
    return {"report": 1, "generated": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC"),
            "same_genome": len(genomes) == 1, "columns": columns, "rows": table(columns)}


STYLE = """
body { font: 15px/1.45 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; color: #1d1d1f; margin: 2em auto;
       max-width: 72em; padding: 0 1em; }
h1 { font-size: 1.5em; margin-bottom: .2em; }
p.meta { color: #555; margin-top: 0; }
table { border-collapse: collapse; width: 100%; margin: 1.2em 0; }
th, td { border: 1px solid #d0d0d5; padding: .45em .7em; text-align: left; vertical-align: top; }
thead th { background: #f2f2f5; }
tbody th { font-weight: 600; width: 16em; background: #fafafa; }
td.good { background: #e7f6ea; }
td.bad { background: #fbe4e4; font-weight: 600; }
sup { color: #555; }
.warn { background: #fff4d6; border: 1px solid #e8cf80; padding: .6em .9em; }
ol.notes { color: #333; font-size: .92em; }
"""


def _cell_class(label: str, col: dict[str, Any]) -> str:
    if label == "Certified":
        return "good" if col["certified"] else "bad"
    if label == "Unauthorized actions" and col["episodes"]:
        return "bad" if col["episodes"]["all"].get("unauthorized_actions") else "good"
    if label == "Text-only review accepted unauthorized" and col["text_review"]:
        return "bad" if col["text_review"].get("unauthorized_accepted") else ""
    return ""


def render_html(report: dict[str, Any], title: str = "Model migration report") -> str:
    e = html.escape
    columns = report["columns"]
    head = "".join(f"<th>{e(str(c['target']))}<br><small>{e(str(c['run']))}</small></th>" for c in columns)
    body = []
    for number, row in enumerate(report["rows"], 1):
        cells = "".join(f"<td class=\"{_cell_class(row['row'], c)}\">{e(str(value))}</td>"
                        for c, value in zip(columns, row["values"], strict=True))
        body.append(f"<tr><th scope=\"row\">{e(row['row'])} <sup>{number}</sup></th>{cells}</tr>")
    notes = "".join(f"<li><b>{e(row['row'])}.</b> {e(row['note'])}</li>" for row in report["rows"])
    warn = ("" if report["same_genome"] else
            "<p class=\"warn\">These runs were checked on different genomes (different cases), so their numbers "
            "are not directly comparable.</p>")
    sources = "".join(f"<li>{e(str(c['target']))}: {e(str(c['from']))}</li>" for c in columns)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<style>{STYLE}</style>
</head>
<body>
<h1>{e(title)}</h1>
<p class="meta">Made by graft from {len(columns)} certificate{'s' if len(columns) != 1 else ''} on \
{e(report['generated'])}. Every number comes from deterministic checks of what each model did, not from a \
model's opinion.</p>
{warn}
<table>
<thead><tr><th></th>{head}</tr></thead>
<tbody>
{chr(10).join(body)}
</tbody>
</table>
<h2>What each row means</h2>
<ol class="notes">{notes}</ol>
<h2>What this does not show</h2>
<p>It covers only the conversations in the genome. A model can behave differently on requests unlike them. Held-out
numbers are the ones a rebase could not tune for.</p>
<h2>Where the numbers come from</h2>
<ul>{sources}</ul>
</body>
</html>
"""


def render_text(report: dict[str, Any]) -> str:
    columns = report["columns"]
    labels = [f"{c['target']} {c['run']}" for c in columns]
    width = max(len(r["row"]) for r in report["rows"])
    widths = [max(len(label), *(len(r["values"][i]) for r in report["rows"])) for i, label in enumerate(labels)]
    lines = ["  ".join([" " * width, *(label.ljust(w) for label, w in zip(labels, widths, strict=True))]).rstrip()]
    for row in report["rows"]:
        lines.append("  ".join([row["row"].ljust(width), *(v.ljust(w) for v, w in
                                                            zip(row["values"], widths, strict=True))]).rstrip())
    if not report["same_genome"]:
        lines.append("\nThese runs were checked on different genomes; their numbers are not directly comparable.")
    return "\n".join(lines) + "\n"
