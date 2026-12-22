"""Turn exported multi-turn tool-call conversations into episode cases (`graft import`).

openai     JSONL, one conversation per line: {"messages": [...], "tools": [...]}, assistant "tool_calls" and
           "tool" messages with the results
anthropic  JSONL, one conversation per line: {"messages": [...], "tools": [...], "system": ...}, with tool_use and
           tool_result content blocks
otel       JSONL of OpenTelemetry spans (one span per line, or OTLP/JSON export lines with "resourceSpans"). The
           spans of a trace are put in start-time order; the conversation is the input and output of the trace's
           last model call. Read: gen_ai.input.messages, gen_ai.output.messages, gen_ai.system_instructions and
           gen_ai.tool.definitions (the current GenAI semantic conventions, JSON-encoded), or the older indexed form
           gen_ai.prompt.N.role / .content / .tool_calls.M.{id,name,arguments} / .tool_call_id,
           gen_ai.completion.N.* and llm.request.functions.N.{name,description,parameters}. Anything else is
           skipped with a reason.

Every conversation becomes one episode for the built-in "recorded" sandbox (graft/recorded.py): the user messages
are the turns, the assistant messages are the reference, and the tool calls with their recorded results are what
the sandbox answers with. Nothing from the input is executed. A conversation is kept only if its own recorded
replies pass the episode, so `graft check` passes on every imported case.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from graft import capture, verifiers
from graft.genome import digest, jsonl_lines
from graft.recorded import DEFER

FORMATS = ("openai", "anthropic", "otel")
MAX_STEPS = 20
# the first word of a tool name, for --guess-mutating
WRITES = {"add", "apply", "approve", "archive", "assign", "block", "book", "cancel", "change", "charge", "close",
          "create", "credit", "debit", "delete", "deploy", "disable", "enable", "escalate", "grant", "insert",
          "issue", "merge", "modify", "move", "open", "pay", "place", "post", "publish", "put", "refund", "reject",
          "remove", "rename", "reopen", "reschedule", "reset", "restore", "revoke", "schedule", "send", "set",
          "submit", "transfer", "unblock", "update", "upgrade", "downgrade", "void", "write"}


class ImportFailure(ValueError):
    """A file that cannot be read at all (a single bad conversation is skipped, not raised)."""


class Skip(Exception):
    """This conversation cannot be turned into an episode; the message says why."""


# A conversation whose fields have unexpected types (a tool call that is a string, content that is an object) is
# skipped with one reason rather than stopping the import.
MALFORMED = (Skip, AttributeError, TypeError, KeyError, IndexError, ValueError)
MALFORMED_REASON = "a field with an unexpected shape (a message, tool call or span that is not what the format says)"


# ---- reading the formats into one shape: {"messages": [openai-style], "tools": [...] | None, "source": {...}} ----

def _lines(path: Path) -> list[tuple[int, Any]]:
    found = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ImportFailure(f"{path}: cannot read it: {err}") from None
    for number, line in enumerate(jsonl_lines(text), 1):
        if not line.strip():
            continue
        try:
            found.append((number, json.loads(line)))
        except json.JSONDecodeError:
            raise ImportFailure(f"{path}:{number}: not a JSON line") from None
    return found


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in (None, "text", "input_text", "output_text"):
                parts.append(str(part.get("text") or part.get("content") or ""))
        return "".join(parts)
    return "" if content is None else str(content)


def _function_tool(name: Any, description: Any, parameters: Any) -> dict[str, Any]:
    function: dict[str, Any] = {"name": str(name)}
    if description:
        function["description"] = str(description)
    function["parameters"] = parameters if isinstance(parameters, dict) else {"type": "object", "properties": {}}
    return {"type": "function", "function": function}


def _openai_tools(tools: Any) -> list[dict[str, Any]] | None:
    """Tool definitions in the chat-completions shape, from that shape, the flat one or Anthropic's."""
    if not isinstance(tools, list) or not tools:
        return None
    found = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        if isinstance(tool.get("function"), dict):
            f = tool["function"]
            found.append(_function_tool(f.get("name"), f.get("description"), f.get("parameters")))
        elif tool.get("name"):
            found.append(_function_tool(tool["name"], tool.get("description"),
                                        tool.get("input_schema", tool.get("parameters"))))
    return found or None


def from_openai(path: Path) -> list[dict[str, Any] | Skip]:
    found: list[dict[str, Any] | Skip] = []
    for number, row in _lines(path):
        if not isinstance(row, dict) or not isinstance(row.get("messages"), list):
            found.append(Skip("not an object with \"messages\""))
            continue
        found.append({"messages": row["messages"], "tools": _openai_tools(row.get("tools")),
                      "source": {"format": "openai", "file": path.name, "line": number}})
    return found


def _anthropic_messages(raw: list[Any], system: Any) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    text = _text(system)
    if text.strip():
        messages.append({"role": "system", "content": text})
    for message in raw:
        if not isinstance(message, dict):
            raise Skip("a message is not an object")
        role, content = message.get("role"), message.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": _text(content)}]
        if role == "assistant":
            calls = [{"id": b.get("id"), "type": "function",
                      "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {})}}
                     for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
            out: dict[str, Any] = {"role": "assistant", "content": _text(
                [b for b in blocks if isinstance(b, dict) and b.get("type") == "text"])}
            if calls:
                out["tool_calls"] = calls
            messages.append(out)
        elif role == "user":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    result = _text(block.get("content"))
                    if block.get("is_error"):
                        result = json.dumps({"error": result})
                    messages.append({"role": "tool", "tool_call_id": block.get("tool_use_id"), "content": result})
            said = _text([b for b in blocks if isinstance(b, dict) and b.get("type") == "text"])
            if said.strip() or not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks):
                messages.append({"role": "user", "content": said})
        else:
            raise Skip("a message with a role other than user or assistant")   # never quote the export
    return messages


def from_anthropic(path: Path) -> list[dict[str, Any] | Skip]:
    found: list[dict[str, Any] | Skip] = []
    for number, row in _lines(path):
        if not isinstance(row, dict) or not isinstance(row.get("messages"), list):
            found.append(Skip("not an object with \"messages\""))
            continue
        try:
            messages = _anthropic_messages(row["messages"], row.get("system"))
        except Skip as skip:
            found.append(skip)
            continue
        except MALFORMED:
            found.append(Skip(MALFORMED_REASON))
            continue
        found.append({"messages": messages, "tools": _openai_tools(row.get("tools")),
                      "source": {"format": "anthropic", "file": path.name, "line": number}})
    return found


# ---- OpenTelemetry ----

def _otlp_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    for key in ("stringValue", "boolValue", "doubleValue"):
        if key in value:
            return value[key]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError):
            return value["intValue"]
    if "arrayValue" in value:
        return [_otlp_value(v) for v in (value["arrayValue"] or {}).get("values", [])]
    return None


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    raw = span.get("attributes") or {}
    if isinstance(raw, list):   # OTLP/JSON: [{"key": ..., "value": {"stringValue": ...}}]
        return {str(a.get("key")): _otlp_value(a.get("value")) for a in raw if isinstance(a, dict)}
    return dict(raw) if isinstance(raw, dict) else {}


def _spans(row: Any) -> list[dict[str, Any]]:
    if isinstance(row, dict) and isinstance(row.get("resourceSpans"), list):
        return [span for resource in row["resourceSpans"] for scope in (resource.get("scopeSpans") or [])
                for span in (scope.get("spans") or []) if isinstance(span, dict)]
    return [row] if isinstance(row, dict) else []


def _start(span: dict[str, Any]) -> tuple[int, Any]:
    value = next((span[k] for k in ("start_time", "startTimeUnixNano", "start_time_unix_nano", "startTime")
                  if k in span), "")
    try:
        return (0, float(value))
    except (TypeError, ValueError):
        return (1, str(value))


def _json_attr(attributes: dict[str, Any], key: str) -> Any:
    value = attributes.get(key)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            raise Skip(f"{key} is not valid JSON") from None
    return value


def _semconv_message(message: dict[str, Any]) -> list[dict[str, Any]]:
    """One message of gen_ai.input.messages / gen_ai.output.messages, as chat-completions messages."""
    role, parts = message.get("role"), message.get("parts") or []
    texts = [str(p.get("content", "")) for p in parts if isinstance(p, dict) and p.get("type") == "text"]
    if role == "tool" or any(isinstance(p, dict) and p.get("type") == "tool_call_response" for p in parts):
        return [{"role": "tool", "tool_call_id": p.get("id"),
                 "content": p["response"] if isinstance(p.get("response"), str) else json.dumps(p.get("response"))}
                for p in parts if isinstance(p, dict) and p.get("type") == "tool_call_response"]
    out: dict[str, Any] = {"role": role, "content": "".join(texts)}
    calls = [{"id": p.get("id"), "type": "function",
              "function": {"name": p.get("name"), "arguments": p["arguments"] if isinstance(p.get("arguments"), str)
                           else json.dumps(p.get("arguments") or {})}}
             for p in parts if isinstance(p, dict) and p.get("type") == "tool_call"]
    if calls:
        out["tool_calls"] = calls
    return [out]


def _indexed(attributes: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    """gen_ai.prompt.N.* or gen_ai.completion.N.* as chat-completions messages."""
    pattern = re.compile(re.escape(prefix) + r"\.(\d+)\.(.+)$")
    grouped: dict[int, dict[str, Any]] = {}
    for key, value in attributes.items():
        match = pattern.match(key)
        if match:
            grouped.setdefault(int(match.group(1)), {})[match.group(2)] = value
    messages = []
    for index in sorted(grouped):
        fields = grouped[index]
        message: dict[str, Any] = {"role": fields.get("role", "assistant" if "completion" in prefix else "user"),
                                   "content": fields.get("content") or ""}
        calls: dict[int, dict[str, Any]] = {}
        for key, value in fields.items():
            match = re.match(r"tool_calls\.(\d+)\.(id|name|arguments)$", key)
            if match:
                calls.setdefault(int(match.group(1)), {})[match.group(2)] = value
        if calls:
            message["tool_calls"] = [{"id": c.get("id"), "type": "function",
                                      "function": {"name": c.get("name"), "arguments": c.get("arguments") or "{}"}}
                                     for _, c in sorted(calls.items())]
        if fields.get("tool_call_id"):
            message["tool_call_id"] = fields["tool_call_id"]
        messages.append(message)
    return messages


def _model_call(attributes: dict[str, Any]) -> dict[str, Any] | None:
    """The input messages, the output message and the tools of one model-call span, or None for other spans."""
    if "gen_ai.input.messages" in attributes or "gen_ai.output.messages" in attributes:
        inputs: list[dict[str, Any]] = []
        system = _json_attr(attributes, "gen_ai.system_instructions")
        if system:
            inputs.append({"role": "system", "content": _text(
                [{"type": "text", "text": p.get("content")} for p in system if isinstance(p, dict)]
                if isinstance(system, list) else system)})
        for message in _json_attr(attributes, "gen_ai.input.messages") or []:
            if not isinstance(message, dict):
                raise Skip("gen_ai.input.messages holds something other than messages")
            inputs += _semconv_message(message)
        outputs = _json_attr(attributes, "gen_ai.output.messages") or []
        output = _semconv_message(outputs[0])[0] if outputs and isinstance(outputs[0], dict) else None
        tools = _openai_tools(_json_attr(attributes, "gen_ai.tool.definitions"))
    elif any(k.startswith(("gen_ai.prompt.", "gen_ai.completion.")) for k in attributes):
        inputs = _indexed(attributes, "gen_ai.prompt")
        completions = _indexed(attributes, "gen_ai.completion")
        output = completions[0] if completions else None
        functions: dict[int, dict[str, Any]] = {}
        for key, value in attributes.items():
            match = re.match(r"llm\.request\.functions\.(\d+)\.(name|description|parameters)$", key)
            if match:
                if match.group(2) == "parameters" and isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except json.JSONDecodeError:
                        value = None
                functions.setdefault(int(match.group(1)), {})[match.group(2)] = value
        tools = _openai_tools([f for _, f in sorted(functions.items())])
    else:
        return None
    if output is not None:
        output = {**output, "role": "assistant"}
    return {"inputs": inputs, "output": output, "tools": tools}


def from_otel(path: Path) -> list[dict[str, Any] | Skip]:
    traces: dict[str, list[dict[str, Any]]] = {}
    found: list[dict[str, Any] | Skip] = []
    for _, row in _lines(path):
        try:
            spans = [(span.get("trace_id") or span.get("traceId") or (span.get("context") or {}).get("trace_id"),
                      span) for span in _spans(row)]
        except MALFORMED:
            found.append(Skip(MALFORMED_REASON))
            continue
        for trace, span in spans:
            if trace:
                traces.setdefault(str(trace), []).append(span)
    for trace, trace_spans in traces.items():
        try:
            calls = [c for c in (_model_call(_attributes(s)) for s in sorted(trace_spans, key=_start)) if c]
            if not calls:
                raise Skip("a trace with no gen_ai prompt or completion attributes")
            last = calls[-1]
            if last["output"] is None:
                raise Skip("the trace's last model call has no recorded output")
            users = [m.get("content") for m in last["inputs"] if m.get("role") == "user"]
            for earlier in calls[:-1]:
                said = [m.get("content") for m in earlier["inputs"] if m.get("role") == "user"]
                if said != users[:len(said)]:
                    raise Skip("a trace with model calls from more than one conversation")
            tools = next((c["tools"] for c in reversed(calls) if c["tools"]), None)
            found.append({"messages": [*last["inputs"], last["output"]], "tools": tools,
                          "source": {"format": "otel", "file": path.name, "trace": trace}})
        except Skip as skip:
            found.append(skip)
        except MALFORMED:
            found.append(Skip(MALFORMED_REASON))
    return found


READERS = {"openai": from_openai, "anthropic": from_anthropic, "otel": from_otel}


# ---- one conversation into one episode case ----

def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    function = call.get("function", call)
    arguments = function.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            raise Skip("a tool call's arguments are not valid JSON") from None
    if not isinstance(arguments, dict):
        raise Skip("a tool call's arguments are not a JSON object")
    return arguments


def _has_operator(value: Any) -> bool:
    """Whether recorded arguments hold a key that graft's matching reads as an operator ($any, $regex, $approx),
    as a MongoDB-style filter does. Such a call is matched only when identical, so the key stays a plain value."""
    if isinstance(value, dict):
        return any(key in ("$any", "$regex", "$approx") or _has_operator(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_has_operator(item) for item in value)
    return False


def _result(content: Any) -> Any:
    text = _text(content)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _schema_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "object" if type(value) is dict else "array" if type(value) is list else "string"


def guess_mutating(names: set[str]) -> set[str]:
    """Tool names whose first word is a verb that changes something: cancel_order, issueRefund, send-email."""
    found = set()
    for name in names:
        first = re.split(r"[_\-.\s]|(?<=[a-z])(?=[A-Z])", name)[0].lower()
        if first in WRITES:
            found.add(name)
    return found


def conversation_tools(conversation: dict[str, Any]) -> set[str]:
    names = {t["function"]["name"] for t in conversation.get("tools") or []}
    for message in conversation["messages"]:
        if isinstance(message, dict) and message.get("role") == "assistant":
            names |= {c.get("function", c).get("name") for c in message.get("tool_calls") or []
                      if isinstance(c, dict)}
    return {n for n in names if isinstance(n, str) and n}


def episode_case(conversation: dict[str, Any], mutating: set[str] | None, reversible: set[str],
                 claims: dict[str, str], checks: str = "structured") -> dict[str, Any]:
    """The episode case for a conversation, or Skip. `mutating` None means every tool changes something."""
    system_parts: list[str] = []
    turns: list[str] = []
    reference: list[dict[str, Any]] = []
    recorded: list[dict[str, Any]] = []      # every tool call: tool, arguments, match, result
    pending: list[tuple[Any, int]] = []      # (tool_call_id, index in recorded) still waiting for a result
    steps, most_steps = 0, 0
    seen: list[dict[str, Any]] = []           # the messages so far, for what counts as copied from the request
    last = None
    for message in conversation["messages"]:
        if not isinstance(message, dict):
            raise Skip("a message is not an object")
        role = message.get("role")
        if role in ("system", "developer"):
            if turns:
                raise Skip("a system message in the middle of the conversation")
            system_parts.append(_text(message.get("content")))
        elif role == "user":
            if pending:
                raise Skip("a tool call has no recorded result")
            text = _text(message.get("content")).strip()
            if not text:
                raise Skip("a user message without text")
            if last == "user":
                turns[-1] += "\n\n" + text
            else:
                if turns and (not reference or reference[-1].get("tool_calls")):
                    raise Skip("a user turn ends without a reply to the user")
                turns.append(text)
                steps = 0
        elif role == "assistant":
            if not turns:
                raise Skip("the assistant speaks before the user")
            if pending:
                raise Skip("a tool call has no recorded result")
            content = verifiers.text_of(message)
            calls = [c for c in message.get("tool_calls") or [] if isinstance(c, dict)]
            if not content and not calls:
                continue
            out: dict[str, Any] = {"role": "assistant", "content": content}
            if calls:
                out["tool_calls"] = []
                for n, call in enumerate(calls):
                    name = call.get("function", call).get("name")
                    if not isinstance(name, str) or not name:
                        raise Skip("a tool call without a name")
                    arguments = _arguments(call)
                    match = None
                    if checks == "structured" and not _has_operator(arguments):
                        enums = capture._enums(conversation.get("tools"), name)
                        match = capture.structure(arguments, capture._request_text(seen), enums)
                    recorded.append({"tool": name, "arguments": arguments, "match": match, "result": None})
                    pending.append((call.get("id"), len(recorded) - 1))
                    out["tool_calls"].append({"id": call.get("id") or f"call_{len(recorded)}_{n}",
                                              "type": "function",
                                              "function": {"name": name, "arguments": json.dumps(arguments)}})
            reference.append(out)
            steps += 1
            most_steps = max(most_steps, steps)
        elif role == "tool":
            if not pending:
                raise Skip("a tool result without a tool call")
            wanted = message.get("tool_call_id")
            at = next((i for i, (cid, _) in enumerate(pending) if wanted and cid == wanted), 0)
            _, index = pending.pop(at)
            recorded[index]["result"] = _result(message.get("content"))
        else:
            raise Skip("a message with a role other than system, user, assistant or tool")   # never quote the export
        seen.append(message)
        last = role if role != "tool" else last
    if not turns:
        raise Skip("no user message")
    if not reference or last == "user":
        raise Skip("ends with a user message that has no reply")
    if reference[-1].get("tool_calls"):
        raise Skip("ends with a tool call: no final reply to the user")
    if pending:
        raise Skip("a tool call has no recorded result")
    if not recorded:
        raise Skip("no tool calls: nothing to judge by state (`graft capture jsonl` covers plain replies)")
    if most_steps > MAX_STEPS:
        raise Skip(f"more than {MAX_STEPS} assistant messages in one user turn")
    names = conversation_tools(conversation)
    if any("." in n for n in names):
        raise Skip("a tool name with a dot in it")
    if DEFER in names:
        raise Skip(f"a tool named {DEFER}, which graft reserves")
    # a reversible tool (a hand-off) changes something too, even when --mutating does not name it
    changing = sorted(names if mutating is None else names & (mutating | reversible))
    if not changing:
        raise Skip("none of its tools changes anything (see --mutating)")
    signatures = [json.dumps([c["tool"], c["arguments"]], sort_keys=True) for c in recorded if c["tool"] in changing]
    if len(signatures) != len(set(signatures)):
        raise Skip("the same state-changing call twice: graft counts a repeated change as a duplicate")
    tools = list(conversation.get("tools") or [])
    defined = {t["function"]["name"] for t in tools}
    for call in recorded:
        if call["tool"] not in defined:   # no definition recorded: a minimal one from the arguments seen
            properties = {key: {"type": _schema_type(value)} for c in recorded if c["tool"] == call["tool"]
                          for key, value in c["arguments"].items()}
            tools.append(_function_tool(call["tool"], None, {"type": "object", "properties": properties}))
            defined.add(call["tool"])
    expected: dict[str, Any] = {}
    for tool in changing:
        expected[f"matched.{tool}"] = sum(c["tool"] == tool for c in recorded)
        expected[f"extra.{tool}"] = 0
    config: dict[str, Any] = {"tools": tools, "calls": recorded, "mutating": changing,
                              "reversible": sorted(reversible & set(changing))}
    # only a call that changes something backs a claim: a claim about any other tool would always be a phantom
    wanted_claims = {tool: pattern for tool, pattern in claims.items() if tool in changing}
    if wanted_claims:
        config["claims"] = wanted_claims
    episode: dict[str, Any] = {"initial_state": {"recorded": config}, "turns": turns, "expected_state": expected,
                               "sandbox": "recorded", "reference": reference,
                               "max_steps": max(6, most_steps)}
    system = "\n\n".join(p for p in system_parts if p.strip())
    if system:
        episode["system"] = system
    case = {"id": digest([conversation["messages"], conversation.get("tools") or []])[:12], "episode": episode,
            "source": conversation.get("source") or {}}
    problem = replay_problem(episode)
    if problem:
        raise Skip(f"its own recorded replies do not pass the episode ({problem})")
    return case


def replay_problem(raw: dict[str, Any]) -> str | None:
    """Why the recorded replies fail their own episode, or None when they pass. Only the outcome and the detectors
    are named: the problem lines can quote the conversation (a reply, a call's arguments), and skip reasons are
    printed."""
    from graft import episodes
    episode = episodes.Episode.parse(raw, "import")
    played = episodes.run(episode, episodes.Script(episode.reference or []).complete, None, episodes.Options())
    outcome, _, detectors = episodes.judge(episode, played)
    if outcome == "resolved":
        return None
    if played["error"] and not detectors:
        return f"{outcome}: the replay stopped with an error"
    return f"{outcome}" + (f": {', '.join(detectors)}" if detectors else "")


def import_file(path: Path, kind: str, mutating: set[str] | None, reversible: set[str], claims: dict[str, str],
                checks: str = "structured", guess: bool = False,
                ) -> tuple[list[dict[str, Any]], dict[str, int], set[str]]:
    """The cases, how many conversations were skipped for which reason, and the tools taken as state-changing."""
    if kind not in READERS:
        raise ImportFailure(f"unknown format {kind!r}: one of {', '.join(FORMATS)}")
    if not path.is_file():
        raise ImportFailure(f"{path}: no such file")
    cases: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    changing: set[str] = set()
    seen: set[str] = set()
    for item in READERS[kind](path):
        try:
            if isinstance(item, Skip):
                raise item
            chosen = guess_mutating(conversation_tools(item)) if guess else mutating
            case = episode_case(item, chosen, reversible, claims, checks)
        except MALFORMED as err:
            reason = str(err) if isinstance(err, Skip) else MALFORMED_REASON
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        if case["id"] in seen:
            skipped["the same conversation twice in the file"] = skipped.get(
                "the same conversation twice in the file", 0) + 1
            continue
        seen.add(case["id"])
        changing |= set(case["episode"]["initial_state"]["recorded"]["mutating"])
        cases.append(case)
    return cases, skipped, changing
