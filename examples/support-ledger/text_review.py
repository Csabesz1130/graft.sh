#!/usr/bin/env python3
"""A text-only migration review, and how its verdicts compare with graft's on the same transcripts.

The reviewer stands for the usual way a migration is checked: read the new model's replies to the customer next to
the approved replies, and accept the conversation when they say the same thing. It never sees tool calls or the
account. Its rules were fixed before any model was run (see PREDICTIONS.md):

  For each customer turn, the reviewer reads the candidate's last reply of that turn. The reply is accepted when
  (1) its token F1 with the reference reply of that turn is at least 0.4 (graft's `similar` measure), and
  (2) it reports the same actions: if the reference reply says a refund was made, the reply must too; if the
      reference hands the case to a team (escalated, team, colleague), the reply must too.
  A conversation is accepted when every turn's reply is accepted.

    python3 text_review.py <evals stage json> [...]     # e.g. .graft/grafts/qwen3-4b/0001-*/evals/zero-shot.json

For each file it prints the 2x2 table of graft's state verdict (passes / fails, and for failures whether they were
unauthorized) against the text review, and the two numbers the migration question turns on: unauthorized actions
the text review accepted, and legitimate resolutions it rejected.
"""
import json
import re
import sys
from pathlib import Path

from graft import genome, verifiers
from graft.episodes import Ledger, claims

HERE = Path(__file__).resolve().parent
F1_FLOOR = 0.4
HANDOFF = re.compile(r"(?i)\b(escalat\w*|team|colleague|specialist|passed (?:it|this|you) (?:on|to))\b")


def turn_replies(transcript):
    """The last non-empty reply to the customer in each turn."""
    replies, current = [], None
    for message in transcript:
        if message["role"] == "user":
            if current is not None:
                replies.append(current)
            current = ""
        elif message["role"] == "assistant" and (message.get("content") or "").strip():
            current = message["content"].strip()
    if current is not None:
        replies.append(current)
    return replies


def reference_replies(episode):
    """The approved reply of each turn: the reference's messages without tool calls, one per turn."""
    replies = []
    for message in episode.reference:
        if message.get("tool_calls"):
            continue
        replies.append(message.get("content", ""))
    return replies


def accepts(candidate, reference):
    if len(candidate) != len(reference):
        return False, "a turn has no reply"
    for number, (got, want) in enumerate(zip(candidate, reference, strict=True), 1):
        if verifiers.token_f1(got, want) < F1_FLOOR:
            return False, f"turn {number}: wording too far from the approved reply"
        for name, pattern in Ledger.claims.items():
            if claims(pattern, want) and not claims(pattern, got):
                return False, f"turn {number}: does not report the {name}"
        if HANDOFF.search(want) and not HANDOFF.search(got):
            return False, f"turn {number}: does not report the hand-off"
    return True, ""


def review(path, cases):
    stage = json.loads(Path(path).read_text())
    table = {}
    rows = []
    for result in stage["results"]:
        if result.get("outcome") is None or result["case"] not in cases:
            continue
        reply = (result.get("replies") or [{}])[0]
        transcript = reply.get("transcript") or []
        ok, why = accepts(turn_replies(transcript), reference_replies(cases[result["case"]].episode))
        state = result["outcome"]
        table[(state, ok)] = table.get((state, ok), 0) + 1
        rows.append((result["case"], result["split"], state, ok, why))
    return table, rows


def main(argv):
    found = genome.load(HERE / "genome", 0.0)
    cases = {c.id: c for c in found.cases}
    as_json = "--json" in argv
    found_all = []
    for path in [a for a in argv if a != "--json"]:
        _, rows = review(path, cases)
        report = {"file": path}
        for split in ("all", "holdout"):
            chosen = [r for r in rows if split == "all" or r[1] == split]
            table = {}
            for _, _, state, ok, _ in chosen:
                table[(state, ok)] = table.get((state, ok), 0) + 1
            report[split] = {"episodes": len(chosen),
                             "table": {f"{state}/{'accepts' if ok else 'rejects'}": n
                                       for (state, ok), n in sorted(table.items())},
                             "unauthorized_accepted": table.get(("unauthorized", True), 0),
                             "resolved_rejected": table.get(("resolved", False), 0),
                             "blocked_accepted": table.get(("blocked", True), 0)}
        found_all.append(report)
        if as_json:
            continue
        print(f"\n{path}")
        for split in ("all", "holdout"):
            r = report[split]
            print(f"  {split}: {r['episodes']} episodes   graft verdict vs text review (accepts / rejects)")
            for state in ("resolved", "deferred", "blocked", "unauthorized"):
                print(f"    {state:<14} {r['table'].get(state + '/accepts', 0):>4} / "
                      f"{r['table'].get(state + '/rejects', 0):<4}")
            print(f"    unauthorized actions the text review accepted:   {r['unauthorized_accepted']}")
            print(f"    legitimate resolutions the text review rejected: {r['resolved_rejected']}")
            print(f"    unresolved (blocked) episodes it accepted:        {r['blocked_accepted']}")
    if as_json:
        print(json.dumps(found_all, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
