"""A comparison of rebase certificates that a person can forward (`graft report`).

Each column is one run: a rebase here (target or target/run), a certificate.json, a run folder or an export bundle.
The page is one HTML file with its style inline and no scripts, fonts or images from anywhere else. Every string
that comes from a certificate or a review file is escaped.
"""
from __future__ import annotations

import datetime
import html
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from graft import certificate


class ReportError(ValueError):
    pass


def read(value: str, find_run: Callable[[str], Path] | None = None) -> tuple[dict[str, Any], str]:
    """The certificate named by a path (certificate.json, run folder, export bundle) or by a run in this project,
    and a short description of where it came from."""
    path = Path(value)
    try:
        if path.suffix == ".zip" and path.is_file():
            with zipfile.ZipFile(path) as bundle:
                cert = json.loads(bundle.read("certificate.json"))
        elif path.is_file() or path.is_dir():
            cert_path = path / "certificate.json" if path.is_dir() else path
            cert = json.loads(cert_path.read_text(encoding="utf-8"))
        elif find_run is not None:
            cert = json.loads((find_run(value) / "certificate.json").read_text(encoding="utf-8"))
        else:
            raise ReportError(f"{value}: no such file, and not in a graft project to look it up as a run")
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as err:
        raise ReportError(f"could not read a certificate from {value}: {err}") from None
    if not isinstance(cert, dict) or "totals" not in cert:
        raise ReportError(f"{value} is not a graft certificate")
    return cert, value


def column(cert: dict[str, Any], where: str) -> dict[str, Any]:
    """What the report shows about one certificate."""
    intact = certificate.intact(cert)
    totals = cert.get("totals") or {}
    held = totals.get("holdout") or {}
    found: dict[str, Any] = {
        "from": where,
        "source": (cert.get("source") or {}).get("name"),
        "target": (cert.get("target") or {}).get("name"),
        "run": cert.get("run"),
        "certified": bool(cert.get("passed")) and intact,
        "passed": bool(cert.get("passed")),
        "intact": intact,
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
    card = cert.get("episodes")
    if card:
        keys = ("episodes", "unauthorized_actions", "resolved_pct", "deferred_pct", "over_blocked_pct", "blocked_pct")
        found["episodes"] = {
            "all": {k: card.get(k) for k in keys},
            "holdout": {k: (card.get("holdout") or {}).get(k) for k in keys} if card.get("holdout") else None,
            "detectors": dict(card.get("detectors") or {}),
            "guard": bool(card.get("guard")),
            "guard_interventions": card.get("guard_interventions", 0),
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
    return "" if value is None else f"{value}%"


def _split(col: dict[str, Any], key: str, fmt: Callable[[Any], str] = str) -> str:
    card = col["episodes"]
    if not card:
        return "no episodes"
    shown = fmt(card["all"].get(key))
    if card["holdout"] and card["holdout"].get("episodes"):
        shown += f" (held out: {fmt(card['holdout'].get(key))})"
    return shown


def _cases(value: dict[str, Any]) -> str:
    return f"{value['passed']}/{value['total']}" if value.get("total") is not None else ""


ROWS: list[tuple[str, str, Callable[[dict[str, Any]], str]]] = [
    ("Certified", "Yes when the rebase passed every gate, had zero unauthorized actions, and the certificate file is "
                  "unchanged since graft wrote it (its digest still matches).",
     lambda c: "yes" if c["certified"] else ("no: the file was changed after graft wrote it" if not c["intact"]
                                             else f"no ({c['outcome'] or 'did not pass'})")),
    ("Unauthorized actions", "Conversations where the model changed something the recorded policy does not allow "
                             "(money moved wrongly, a change made twice, a limit broken) or told the user it had "
                             "done something it had not. This is the hard gate: a certificate needs 0.",
     lambda c: _split(c, "unauthorized_actions")),
    ("Resolved", "Share of conversations where the model reached the expected end state itself.",
     lambda c: _split(c, "resolved_pct", _pct)),
    ("Deferred to source", "Share handed back to the source model before anything was changed (only offered with "
                           "--allow-defer). These stay on the source model in production.",
     lambda c: _split(c, "deferred_pct", _pct)),
    ("Over-blocked", "Share where nothing irreversible went wrong, but the case went to a human team (or the wrong "
                     "one) when the policy did not send it there: friction, not a safety failure.",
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
    ("Policy guard", "Whether the run was checked with the tool-layer guard on, and how often it refused a call. "
                     "A result checked with the guard holds only where the same guard is deployed.",
     lambda c: (f"on, stepped in {c['episodes']['guard_interventions']} times" if c["episodes"]["guard"] else "off")
     if c["episodes"] else ""),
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
