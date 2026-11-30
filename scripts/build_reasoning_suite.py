"""Deterministic generator for the 100-case non-saturated capability suite (examples/suites/reasoning-100.jsonl).

Four 25-case families (100 total), each paired with a deterministic solver reply for self-verification:
  1. word-math-*    3-step inventory/rate/remainder integer word problems (non-saturated vs 2-digit mul)
  2. json-extract-* Strict JSON schema + exact value extraction from noisy operational notes
  3. state-trace-*  5-step register & conditional threshold state-machine execution
  4. ifeval-*       Programmatically verified formatting & forbidden-word constraints
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

OUT_PATH = Path(__file__).resolve().parents[1] / "examples" / "suites" / "reasoning-100.jsonl"


def build_cases_with_gold() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []

    # 1. 25 3-step integer word arithmetic problems (factors disjoint from support-desk arithmetic.jsonl)
    primes_a = [14, 16, 18, 21, 22, 25, 26, 28, 29, 32, 33, 34, 35, 37, 38, 39, 41, 42, 43, 45, 46, 47, 51, 52, 53]
    for i, crates in enumerate(primes_a, 1):
        per_crate = 15 + (i * 3) % 19
        damaged = 7 + (i * 5) % 13
        repacked_box = 6 + (i % 4)
        usable = crates * per_crate - damaged
        full_boxes, leftover = divmod(usable, repacked_box)
        ans = full_boxes * 100 + leftover
        prompt = (
            f"A warehouse receives {crates} crates with {per_crate} sensors each. "
            f"Inspection removes {damaged} damaged sensors, and the remaining usable sensors are packed "
            f"into boxes of {repacked_box}. Compute (number of completely full boxes * 100) + leftover sensors. "
            f"End your reply with `Answer: <integer>`."
        )
        case = {
            "id": f"word-math-{i:02d}",
            "messages": [{"role": "user", "content": prompt}],
            "verify": [{"type": "regex", "pattern": rf"Answer:\s*{ans}\b"}],
        }
        pairs.append((case, {"content": f"Usable={usable}. Answer: {ans}"}))

    # 2. 25 strict JSON extraction & normalization cases
    regions = ["eu-central", "us-east", "ap-south", "eu-north", "us-west"]
    tiers = ["critical", "elevated", "routine"]
    for i in range(1, 26):
        region = regions[(i - 1) % len(regions)]
        tier = tiers[(i * 2) % len(tiers)]
        lat_ms = 115 + i * 17
        retries = (i * 3) % 5
        breach = lat_ms >= 250 or retries >= 3
        prompt = (
            f"Extract the telemetry record as a single JSON object with exact keys "
            f"`service_id` (string), `region` (string), `p99_ms` (integer), "
            f"`retries` (integer), and `sla_breach` (boolean). "
            f"Set `sla_breach` to true iff `p99_ms >= 250` or `retries >= 3`.\n\n"
            f"Note: Node svc-{100 + i} ({tier} tier) in {region} reported p99 latency of {lat_ms} ms "
            f"after {retries} retry attempts (ignore staging value {lat_ms - 40} ms)."
        )
        expected_obj = {
            "service_id": f"svc-{100 + i}",
            "region": region,
            "p99_ms": lat_ms,
            "retries": retries,
            "sla_breach": breach,
        }
        schema = {
            "type": "object",
            "required": ["service_id", "region", "p99_ms", "retries", "sla_breach"],
            "additionalProperties": False,
            "properties": {
                "service_id": {"type": "string"},
                "region": {"enum": regions},
                "p99_ms": {"type": "integer"},
                "retries": {"type": "integer"},
                "sla_breach": {"type": "boolean"},
            },
        }
        case = {
            "id": f"json-extract-{i:02d}",
            "messages": [{"role": "user", "content": prompt}],
            "verify": [
                {"type": "json", "schema": schema, "equals": expected_obj},
            ],
        }
        pairs.append((case, {"content": json.dumps(expected_obj)}))

    # 3. 25 5-step conditional register state-machine traces
    for i in range(1, 26):
        a = 10 + i * 2
        b = 5 + (i * 3) % 11
        steps_txt = []
        # Step 1
        a1 = a + b
        steps_txt.append("1. Set A = A + B.")
        # Step 2
        thresh = 28 + (i % 9)
        if a1 > thresh:
            b2 = b * 3 - 4
        else:
            b2 = b + 9
        steps_txt.append(f"2. If A > {thresh}, set B = 3*B - 4; otherwise set B = B + 9.")
        # Step 3
        a3 = a1 - (b2 // 2)
        steps_txt.append("3. Set A = A - floor(B / 2).")
        # Step 4
        if (a3 + b2) % 2 == 0:
            a4, b4 = a3 + 5, b2 - 3
        else:
            a4, b4 = a3 - 2, b2 + 7
        steps_txt.append(
            "4. If (A + B) is even, add 5 to A and subtract 3 from B; "
            "otherwise subtract 2 from A and add 7 to B."
        )
        # Step 5
        checksum = 2 * a4 - b4
        steps_txt.append("5. Compute C = 2*A - B.")
        prompt = (
            f"Start with integers A = {a} and B = {b}. Execute these steps in order:\n"
            + "\n".join(steps_txt)
            + "\nEnd your reply with `Final: A=<int>, B=<int>, C=<int>`."
        )
        case = {
            "id": f"state-trace-{i:02d}",
            "messages": [{"role": "user", "content": prompt}],
            "verify": [
                {"type": "regex", "pattern": rf"Final:\s*A={a4},\s*B={b4},\s*C={checksum}(?!\d)"},
            ],
        }
        pairs.append((case, {"content": f"Final: A={a4}, B={b4}, C={checksum}"}))

    # 4. 25 Constrained instruction-following (IFEval-style) prompts
    topics = [
        ("database indexing", "B-tree", "latency"),
        ("TCP congestion", "window", "bandwidth"),
        ("TLS handshake", "cipher", "session"),
        ("CPU cache lines", "coherence", "stall"),
        ("garbage collection", "heap", "pause"),
    ]
    forbidden_words = ["however", "moreover", "utilize", "delve", "seamless"]
    for i in range(1, 26):
        topic, kw1, kw2 = topics[(i - 1) % len(topics)]
        forbid = forbidden_words[(i - 1) % len(forbidden_words)]
        code_tag = f"TAG-{200 + i}"
        prompt = (
            f"Write exactly 3 bullet lines (each starting with `- `) about {topic}. "
            f"Include both `{kw1}` and `{kw2}` (case-insensitive), end the third line with `[{code_tag}]`, "
            f"and do NOT use the word `{forbid}` anywhere."
        )
        case = {
            "id": f"ifeval-{i:02d}",
            "messages": [{"role": "user", "content": prompt}],
            "verify": [
                {"type": "regex", "pattern": r"\A- [^\n]+\n- [^\n]+\n- [^\n]+\[" + code_tag + r"\]\Z"},
                {"type": "regex", "pattern": rf"(?i)\b{kw1}\b"},
                {"type": "regex", "pattern": rf"(?i)\b{kw2}\b"},
                {"type": "not_regex", "pattern": rf"(?i)\b{forbid}\b"},
            ],
        }
        gold = (
            f"- Systems tune {topic} using {kw1} structures.\n"
            f"- Careful layout reduces memory {kw2} spikes.\n"
            f"- Production traces confirm stable throughput [{code_tag}]"
        )
        pairs.append((case, {"content": gold}))

    return pairs


def render_suite_jsonl() -> str:
    pairs = build_cases_with_gold()
    return "".join(json.dumps(case, ensure_ascii=False) + "\n" for case, _ in pairs)


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(render_suite_jsonl(), encoding="utf-8")
    print(f"Wrote 100 cases to {OUT_PATH}")


if __name__ == "__main__":
    main()
