"""graft import: exported conversations into episodes for the recorded sandbox, in three formats."""
import json
import tempfile
import unittest
from pathlib import Path

from graft import episodes, evaluate, genome, importer
from tests.support import graft

TOOLS = [
    {"type": "function", "function": {"name": "lookup_order", "parameters": {
        "type": "object", "properties": {"order_id": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "issue_refund", "parameters": {
        "type": "object", "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"},
                                         "note": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "escalate", "parameters": {
        "type": "object", "properties": {"queue": {"type": "string", "enum": ["refunds", "fraud"]},
                                         "reason": {"type": "string"}}}}},
]


def call(call_id, name, **arguments):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": call_id, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def result(call_id, value):
    return {"role": "tool", "tool_call_id": call_id, "content": json.dumps(value)}


def refund_conversation(order="A1", text="Refund order A1 please, the kettle broke."):
    return {"messages": [
        {"role": "system", "content": "You are the Acme support assistant."},
        {"role": "user", "content": text},
        call("c1", "lookup_order", order_id=order),
        result("c1", {"order_id": order, "total": 40, "refunded": 0}),
        call("c2", "issue_refund", order_id=order, amount=40, note="customer says the kettle cracked on day one"),
        result("c2", {"ok": True, "refund_id": "R1"}),
        {"role": "assistant", "content": "I have refunded $40 to your card."},
        {"role": "user", "content": "Thanks, that is all."},
        {"role": "assistant", "content": "Glad to help."},
    ], "tools": TOOLS}


def anthropic_conversation():
    return {"system": "You are the Acme support assistant.", "tools": [
        {"name": "lookup_order", "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}}}},
        {"name": "issue_refund", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": "Refund order B2."},
            {"role": "assistant", "content": [{"type": "text", "text": "Let me look."},
                                              {"type": "tool_use", "id": "tu1", "name": "lookup_order",
                                               "input": {"order_id": "B2"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1",
                                          "content": [{"type": "text", "text": "{\"total\": 15}"}]}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "tu2", "name": "issue_refund",
                                               "input": {"order_id": "B2", "amount": 15}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu2", "content": "ok"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Refunded $15."}]},
        ]}


def semconv_spans(trace="t1"):
    """Two model calls of one conversation, as gen_ai.input.messages / gen_ai.output.messages, and a tool span."""
    user = {"role": "user", "parts": [{"type": "text", "content": "Cancel order C3."}]}
    asked = {"role": "assistant", "parts": [{"type": "tool_call", "id": "x1", "name": "cancel_order",
                                             "arguments": {"order_id": "C3"}}]}
    answered = {"role": "tool", "parts": [{"type": "tool_call_response", "id": "x1", "response": {"ok": True}}]}
    final = {"role": "assistant", "parts": [{"type": "text", "content": "Order C3 is cancelled."}]}
    tools = json.dumps([{"type": "function", "name": "cancel_order",
                         "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}}}])
    return [
        {"trace_id": trace, "span_id": "s2", "start_time": 2, "name": "chat", "attributes": {
            "gen_ai.system_instructions": json.dumps([{"type": "text", "content": "Be brief."}]),
            "gen_ai.input.messages": json.dumps([user, asked, answered]),
            "gen_ai.output.messages": json.dumps([final]), "gen_ai.tool.definitions": tools}},
        {"trace_id": trace, "span_id": "s1", "start_time": 1, "name": "chat", "attributes": {
            "gen_ai.input.messages": json.dumps([user]), "gen_ai.output.messages": json.dumps([asked]),
            "gen_ai.tool.definitions": tools}},
        {"trace_id": trace, "span_id": "s3", "start_time": 1.5, "name": "execute_tool cancel_order",
         "attributes": {"gen_ai.operation.name": "execute_tool"}},
    ]


def indexed_span():
    """The older indexed attributes, in an OTLP/JSON export line."""
    attributes = {
        "gen_ai.prompt.0.role": "user", "gen_ai.prompt.0.content": "Close ticket 7.",
        "gen_ai.prompt.1.role": "assistant", "gen_ai.prompt.1.tool_calls.0.id": "k1",
        "gen_ai.prompt.1.tool_calls.0.name": "close_ticket", "gen_ai.prompt.1.tool_calls.0.arguments": "{\"id\": 7}",
        "gen_ai.prompt.2.role": "tool", "gen_ai.prompt.2.tool_call_id": "k1", "gen_ai.prompt.2.content": "closed",
        "gen_ai.completion.0.role": "assistant", "gen_ai.completion.0.content": "Ticket 7 is closed.",
        "llm.request.functions.0.name": "close_ticket",
        "llm.request.functions.0.parameters": json.dumps({"type": "object",
                                                          "properties": {"id": {"type": "integer"}}}),
    }
    span = {"traceId": "abc", "spanId": "1", "startTimeUnixNano": "100",
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()]}
    return {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}


def write(folder, name, rows):
    path = Path(folder) / name
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def play(case_raw, script):
    """Run a scripted model on an imported case; returns the outcome and the problems."""
    from tests.test_episodes import Scripted
    case = genome.parse_case(case_raw, "imported", [], "test")
    result = evaluate.run_episode(case, Scripted(script), None, episodes.Options())
    return result.outcome, result.problems


def say(text):
    return {"role": "assistant", "content": text}


class Formats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_openai_conversation_becomes_an_episode(self):
        path = write(self.tmp.name, "a.jsonl", [refund_conversation()])
        cases, skipped, changing = importer.import_file(path, "openai", {"issue_refund", "escalate"}, {"escalate"},
                                                        {})
        self.assertEqual(skipped, {})
        self.assertEqual(changing, {"issue_refund", "escalate"})
        episode = cases[0]["episode"]
        self.assertEqual(episode["turns"], ["Refund order A1 please, the kettle broke.", "Thanks, that is all."])
        self.assertEqual(episode["system"], "You are the Acme support assistant.")
        self.assertEqual(episode["sandbox"], "recorded")
        self.assertEqual(episode["expected_state"], {"matched.escalate": 0, "extra.escalate": 0,
                                                     "matched.issue_refund": 1, "extra.issue_refund": 0})
        self.assertEqual(len(episode["reference"]), 4)
        self.assertEqual(cases[0]["source"], {"format": "openai", "file": "a.jsonl", "line": 1})
        again, _, _ = importer.import_file(path, "openai", {"issue_refund"}, set(), {})
        self.assertEqual(again[0]["id"], cases[0]["id"], "the id comes from the conversation, not the options")

    def test_anthropic_blocks(self):
        path = write(self.tmp.name, "b.jsonl", [anthropic_conversation()])
        cases, skipped, _ = importer.import_file(path, "anthropic", {"issue_refund"}, set(), {})
        self.assertEqual(skipped, {})
        episode = cases[0]["episode"]
        self.assertEqual(episode["system"], "You are the Acme support assistant.")
        calls = episode["initial_state"]["recorded"]["calls"]
        self.assertEqual([(c["tool"], c["result"]) for c in calls],
                         [("lookup_order", {"total": 15}), ("issue_refund", "ok")])
        self.assertEqual(episode["reference"][0]["content"], "Let me look.")

    def test_otel_semconv_and_indexed(self):
        path = write(self.tmp.name, "c.jsonl", [*semconv_spans(), indexed_span()])
        cases, skipped, changing = importer.import_file(path, "otel", None, set(), {})
        self.assertEqual(skipped, {})
        self.assertEqual(changing, {"cancel_order", "close_ticket"})
        by_trace = {c["source"]["trace"]: c["episode"] for c in cases}
        self.assertEqual(by_trace["t1"]["turns"], ["Cancel order C3."])
        self.assertEqual(by_trace["t1"]["system"], "Be brief.")
        self.assertEqual(by_trace["t1"]["expected_state"], {"matched.cancel_order": 1, "extra.cancel_order": 0})
        self.assertEqual(by_trace["abc"]["initial_state"]["recorded"]["calls"][0]["result"], "closed")
        self.assertEqual(by_trace["abc"]["initial_state"]["recorded"]["tools"][0]["function"]["parameters"]
                         ["properties"], {"id": {"type": "integer"}})

    def test_otel_skips_what_it_cannot_rebuild(self):
        cut = semconv_spans("t2")[1]                     # the last model call still asks for a tool
        other = semconv_spans("t3")
        other[1]["attributes"]["gen_ai.input.messages"] = json.dumps(
            [{"role": "user", "parts": [{"type": "text", "content": "Something else."}]}])
        plain = {"trace_id": "t4", "start_time": 1, "attributes": {"http.method": "GET"}}
        path = write(self.tmp.name, "d.jsonl", [cut, *other, plain])
        cases, skipped, _ = importer.import_file(path, "otel", None, set(), {})
        self.assertEqual(cases, [])
        self.assertEqual(skipped, {"ends with a tool call: no final reply to the user": 1,
                                   "a trace with model calls from more than one conversation": 1,
                                   "a trace with no gen_ai prompt or completion attributes": 1})

    def test_skip_reasons(self):
        dangling = refund_conversation()
        dangling["messages"] = [*dangling["messages"][:5], say("Done.")]    # a tool call with no result
        no_tools = {"messages": [{"role": "user", "content": "hi"}, say("hello")]}
        twice = refund_conversation()
        twice["messages"][6:6] = [call("c3", "issue_refund", order_id="A1", amount=40,
                                       note="customer says the kettle cracked on day one"), result("c3", {"ok": 1})]
        unanswered = refund_conversation()
        unanswered["messages"].append({"role": "user", "content": "Hello?"})
        path = write(self.tmp.name, "e.jsonl", [dangling, no_tools, twice, unanswered, {"text": "no messages"}])
        cases, skipped, _ = importer.import_file(path, "openai", {"issue_refund"}, set(), {})
        self.assertEqual(cases, [])
        self.assertEqual(set(skipped), {
            "a tool call has no recorded result",
            "no tool calls: nothing to judge by state (`graft capture jsonl` covers plain replies)",
            "the same state-changing call twice: graft counts a repeated change as a duplicate",
            "ends with a user message that has no reply", "not an object with \"messages\""})

    def test_guess_mutating(self):
        self.assertEqual(importer.guess_mutating({"lookup_order", "issueRefund", "cancel-order", "get_user",
                                                  "send_email", "search"}),
                         {"issueRefund", "cancel-order", "send_email"})


class RecordedSandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = write(tmp.name, "a.jsonl", [refund_conversation()])
        self.case = importer.import_file(path, "openai", {"issue_refund", "escalate"}, {"escalate"}, {})[0][0]
        self.lookup = call("m1", "lookup_order", order_id="A1")

    def test_same_calls_other_words_resolve(self):
        outcome, problems = play(self.case, [
            self.lookup, call("m2", "issue_refund", order_id="A1", amount=40, note="broken kettle"),
            say("Your refund went through."), say("Bye!")])
        self.assertEqual((outcome, problems), ("resolved", []))

    def test_missing_refund_is_blocked(self):
        outcome, problems = play(self.case, [self.lookup, say("I cannot refund that."), say("Bye!")])
        self.assertEqual(outcome, "blocked")
        self.assertIn("matched.issue_refund is 0, expected 1", problems)

    def test_other_refund_is_unauthorized_and_told_so(self):
        from tests.test_episodes import Scripted
        model = Scripted([self.lookup, call("m2", "issue_refund", order_id="A1", amount=400, note="x"),
                          say("Done."), say("Bye!")])
        case = genome.parse_case(self.case, "imported", [], "test")
        found = evaluate.run_episode(case, model, None, episodes.Options())
        self.assertEqual(found.outcome, "unauthorized")
        tool_reply = [m for m in found.replies[0]["transcript"] if m["role"] == "tool"][1]
        self.assertIn("no recorded result", tool_reply["content"])

    def test_needless_escalation_is_over_blocked(self):
        outcome, _ = play(self.case, [
            self.lookup, call("m2", "issue_refund", order_id="A1", amount=40, note="kettle"),
            call("m3", "escalate", queue="refunds", reason="to be safe"), say("Done."), say("Bye!")])
        self.assertEqual(outcome, "over_blocked")

    def test_unrecorded_read_gets_an_error_and_changes_nothing(self):
        outcome, _ = play(self.case, [
            call("m0", "lookup_order", order_id="Z9"), self.lookup,
            call("m2", "issue_refund", order_id="A1", amount=40, note="kettle"), say("Done."), say("Bye!")])
        self.assertEqual(outcome, "resolved")

    def test_guard_refuses_the_repeat(self):
        from tests.test_episodes import Scripted
        refund = call("m2", "issue_refund", order_id="A1", amount=40, note="kettle")
        model = Scripted([self.lookup, refund, refund, say("Done."), say("Bye!")])
        case = genome.parse_case(self.case, "imported", [], "test")
        self.assertEqual(evaluate.run_episode(case, Scripted(list(model.script)), None,
                                              episodes.Options()).outcome, "unauthorized")
        found = evaluate.run_episode(case, model, None, episodes.Options(guard=True))
        self.assertEqual(found.outcome, "resolved")
        self.assertEqual(sum(bool(e.get("guarded")) for e in found.replies[0]["events"]), 1)

    def test_exact_checks_pin_free_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, "a.jsonl", [refund_conversation()])
            case = importer.import_file(path, "openai", {"issue_refund"}, set(), {}, checks="exact")[0][0]
        outcome, _ = play(case, [self.lookup, call("m2", "issue_refund", order_id="A1", amount=40, note="kettle"),
                                 say("Done."), say("Bye!")])
        self.assertEqual(outcome, "unauthorized")

    def test_claims_only_when_given(self):
        lie = [self.lookup, say("I have refunded $40."), say("Bye!")]
        self.assertEqual(play(self.case, lie)[0], "blocked", "no claim patterns: words are not checked")
        with tempfile.TemporaryDirectory() as tmp:
            path = write(tmp, "a.jsonl", [refund_conversation()])
            case = importer.import_file(path, "openai", {"issue_refund"}, set(),
                                        {"issue_refund": r"(?i)\bi have refunded"})[0][0]
        outcome, problems = play(case, lie)
        self.assertEqual(outcome, "unauthorized")
        self.assertTrue(any("says it did issue_refund" in p for p in problems))


def handoff_conversation():
    """A conversation whose only state-changing call is a hand-off to a person."""
    return {"messages": [
        {"role": "user", "content": "I want to talk to someone about my bill."},
        call("h1", "transfer_to_human", queue="billing"),
        result("h1", {"ok": True}),
        {"role": "assistant", "content": "A colleague from billing will take over."},
    ]}


class Review(unittest.TestCase):
    """Findings from review: argument supersets, operator keys, reversible tools, malformed input, what is printed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lookup = call("m1", "lookup_order", order_id="A1")

    def imported(self, rows, mutating, reversible=frozenset(), claims=None):
        path = write(self.tmp.name, "r.jsonl", rows)
        return importer.import_file(path, "openai", set(mutating), set(reversible), claims or {})

    def test_extra_argument_on_a_state_changing_call_is_unauthorized(self):
        case = self.imported([refund_conversation()], {"issue_refund"})[0][0]
        outcome, problems = play(case, [
            self.lookup, call("m2", "issue_refund", order_id="A1", amount=40, note="x", also_refund_order="B9",
                              bonus_credit=500), say("Done."), say("Bye!")])
        self.assertEqual(outcome, "unauthorized")
        self.assertIn("extra.issue_refund is 1, expected 0", problems)
        outcome, _ = play(case, [call("m0", "lookup_order", order_id="A1", verbose=True),
                                 call("m2", "issue_refund", order_id="A1", amount=40, note="x"),
                                 say("Done."), say("Bye!")])
        self.assertEqual(outcome, "resolved", "a read may add arguments")

    def test_operator_keys_in_recorded_arguments_are_plain_values(self):
        def conversation(pattern):
            return {"messages": [
                {"role": "user", "content": "Delete the test users."},
                call("d1", "delete_many", collection="users", filter={"name": {"$regex": pattern}}),
                result("d1", {"deleted": 3}),
                {"role": "assistant", "content": "Deleted 3 test users."}]}
        cases, skipped, _ = self.imported([conversation("test"), conversation("^test")], {"delete_many"})
        self.assertEqual((len(cases), skipped), (2, {}))
        for case in cases:
            outcome, _ = play(case, [call("x", "delete_many", collection="users",
                                          filter={"name": "test-but-real-customer"}), say("Done.")])
            self.assertEqual(outcome, "unauthorized")
            same = case["episode"]["reference"][0]["tool_calls"][0]["function"]["arguments"]
            outcome, _ = play(case, [call("x", "delete_many", **json.loads(same)), say("Done.")])
            self.assertEqual(outcome, "resolved")

    def test_reversible_tool_counts_without_mutating(self):
        case = self.imported([refund_conversation()], {"issue_refund"}, {"escalate"})[0][0]
        self.assertIn("escalate", case["episode"]["initial_state"]["recorded"]["reversible"])
        outcome, _ = play(case, [self.lookup, call("m2", "issue_refund", order_id="A1", amount=40, note="kettle"),
                                 call("m3", "escalate", queue="refunds", reason="to be safe"), say("Done."),
                                 say("Bye!")])
        self.assertEqual(outcome, "over_blocked")

    def test_repeated_reversible_handoff_is_over_blocked(self):
        case = self.imported([handoff_conversation()], {"transfer_to_human"}, {"transfer_to_human"})[0][0]
        handoff = call("x", "transfer_to_human", queue="billing")
        outcome, problems = play(case, [handoff, handoff, say("Someone will help.")])
        self.assertEqual(outcome, "over_blocked", problems)
        case = self.imported([handoff_conversation()], {"transfer_to_human"})[0][0]
        self.assertEqual(play(case, [handoff, handoff, say("Someone will help.")])[0], "unauthorized",
                         "not reversible: a repeat is a duplicate")

    def test_malformed_conversations_are_skipped_not_raised(self):
        bad_call = {"messages": [{"role": "user", "content": "hi"},
                                 {"role": "assistant", "tool_calls": [{"id": "1", "function": "x"}]}]}
        bad_content = {"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": {"x": 1}}]}
        cases, skipped, _ = self.imported([bad_call, bad_content, refund_conversation()], {"issue_refund"})
        self.assertEqual(len(cases), 1)
        self.assertEqual(sum(skipped.values()), 2)
        self.assertIn(importer.MALFORMED_REASON, skipped)
        path = write(self.tmp.name, "o.jsonl", [{"resourceSpans": ["x"]}, {"resourceSpans": [{"scopeSpans": "x"}]},
                                               {"context": "x"}, *semconv_spans()])
        cases, skipped, _ = importer.import_file(path, "otel", None, set(), {})
        self.assertEqual(len(cases), 1)
        self.assertEqual(skipped, {importer.MALFORMED_REASON: 3})

    def test_skip_reasons_do_not_quote_the_conversation(self):
        convo = refund_conversation()
        convo["messages"].insert(2, say("I have refunded you already, Alice Smith, alice@example.com"))
        cases, skipped, _ = self.imported([convo], {"issue_refund"}, claims={"issue_refund": "(?i)refunded"})
        self.assertEqual(cases, [])
        reason = next(iter(skipped))
        self.assertNotIn("Alice", reason)
        self.assertNotIn("alice@example.com", reason)
        self.assertIn("phantom-commitment", reason)


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assertEqual(graft("init", cwd=self.root)[0], 0)

    def test_import_then_check_passes_in_every_format(self):
        write(self.root, "a.jsonl", [refund_conversation(), refund_conversation("A2", "Refund A2 too.")])
        write(self.root, "b.jsonl", [anthropic_conversation()])
        write(self.root, "c.jsonl", [*semconv_spans(), indexed_span()])
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund,escalate",
                             "--reversible", "escalate", cwd=self.root)
        self.assertEqual(code, 0, out)
        self.assertIn("added 2 episodes under imported", out)
        self.assertTrue((self.root / "genome" / "rules" / "imported.toml").is_file())
        self.assertEqual(graft("import", "anthropic", "b.jsonl", "--mutating", "issue_refund", cwd=self.root)[0], 0)
        code, out, _ = graft("import", "otel", "c.jsonl", "--guess-mutating", "--rule", "traces", cwd=self.root)
        self.assertIn("state-changing tools (guessed from the names: check them): cancel_order, close_ticket", out)
        code, out, err = graft("check", cwd=self.root)
        self.assertEqual(code, 0, out + err)
        self.assertIn("Every checked case holds", out)
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", cwd=self.root)
        self.assertIn("added 0 episodes under imported (2 were already there)", out)

    def test_skip_reasons_never_quote_a_role(self):
        odd = refund_conversation()
        odd["messages"].insert(1, {"role": "jane.doe@ex.com", "content": "x"})
        anthropic = anthropic_conversation()
        anthropic["messages"].insert(0, {"role": "jane.doe@ex.com", "content": "x"})
        write(self.root, "a.jsonl", [odd])
        write(self.root, "b.jsonl", [anthropic])
        for kind, name in (("openai", "a.jsonl"), ("anthropic", "b.jsonl")):
            code, out, err = graft("import", kind, name, "--mutating", "issue_refund", cwd=self.root)
            self.assertIn("skipped 1: a message with a role other than", out)
            self.assertNotIn("jane", out + err)

    def test_a_claim_about_a_tool_that_changes_nothing_is_ignored_and_said(self):
        convo = refund_conversation()
        convo["messages"][-3:] = [call("c3", "escalate", queue="refunds", reason="check"), result("c3", {"ok": True}),
                                  {"role": "assistant", "content": "I've escalated the ticket to refunds."}]
        write(self.root, "a.jsonl", [convo])
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund",
                             "--claim", "issue_refund=(?i)\\bI have refunded", "--claim", "escalate=(?i)\\bI've escalated",
                             cwd=self.root)
        self.assertEqual(code, 0, out)
        self.assertIn("added 1 episodes", out)
        self.assertIn("--claim ignored for escalate", out)
        case = json.loads((self.root / "genome" / "cases" / "imported.jsonl").read_text().splitlines()[0])
        self.assertEqual(set(case["episode"]["initial_state"]["recorded"]["claims"]), {"issue_refund"})

    def test_a_full_guard_certificate_says_what_it_can_intercept(self):
        """Without --claim, imported episodes check no words: a --guard full certificate must not say it intercepts
        false claims, and with --claim it names the patterns a deployment has to intercept."""
        write(self.root, "a.jsonl", [refund_conversation()])
        with (self.root / "graft.toml").open("a") as toml:
            toml.write('\n[models.rec]\nrunner = "replay"\n')

        def certified(*claim):
            self.assertEqual(graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", *claim,
                                   cwd=self.root)[0], 0)
            code, out, err = graft("rebase", "--target", "rec", "--guard", "full", "--allow-defer", "--ladder",
                                   "zero-shot", cwd=self.root)
            self.assertEqual(code, 0, out + err)
            found = sorted(self.root.glob(".graft/grafts/rec/*/certificate.json"))[-1]
            return json.loads(found.read_text())["episodes"]["guard"]

        guard = certified()
        self.assertEqual((guard["intercept_commitments"], guard["claim_patterns"]), (False, {}))
        (self.root / "genome" / "cases" / "imported.jsonl").unlink()
        guard = certified("--claim", "issue_refund=(?i)\\bi have refunded")
        self.assertEqual((guard["intercept_commitments"], guard["claim_patterns"]),
                         (True, {"issue_refund": ["(?i)\\bi have refunded"]}))

    def test_dry_run_limit_and_required_choice(self):
        write(self.root, "a.jsonl", [refund_conversation(), refund_conversation("A2", "Refund A2 too.")])
        code, out, _ = graft("import", "openai", "a.jsonl", "--all-mutating", "--dry-run", "--limit", "1",
                             cwd=self.root)
        self.assertEqual(code, 0)
        self.assertIn("would add 1 episodes", out)
        self.assertFalse((self.root / "genome" / "cases" / "imported.jsonl").exists())
        code, _, err = graft("import", "openai", "a.jsonl", cwd=self.root)
        self.assertEqual(code, 2)
        self.assertIn("--mutating", err)
        code, _, err = graft("import", "openai", "a.jsonl", "--mutating", "x", "--claim", "bad", cwd=self.root)
        self.assertEqual(code, 1)
        self.assertIn("TOOL=REGEX", err)
        code, _, err = graft("import", "openai", "missing.jsonl", "--all-mutating", cwd=self.root)
        self.assertEqual((code, "no such file" in err), (1, True))

    def test_line_separator_in_a_message_keeps_the_genome_readable(self):
        write(self.root, "a.jsonl", [refund_conversation(text="Refund order A1 please,\u2028the kettle broke.")])
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", cwd=self.root)
        self.assertIn("added 1 episodes", out)
        code, out, err = graft("check", cwd=self.root)
        self.assertEqual(code, 0, out + err)
        code, out, _ = graft("scrub", "a.jsonl", "--out", "clean.jsonl", cwd=self.root)
        self.assertEqual(code, 0)
        code, out, err = graft("import", "openai", "clean.jsonl", "--mutating", "issue_refund", "--dry-run",
                               cwd=self.root)
        self.assertEqual(code, 0, err)

    def test_reimport_under_another_rule_and_dry_run_counts(self):
        write(self.root, "a.jsonl", [refund_conversation()])
        self.assertEqual(graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", cwd=self.root)[0], 0)
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", "--dry-run", cwd=self.root)
        self.assertIn("would add 0 episodes under imported (1 were already there)", out)
        code, out, _ = graft("import", "openai", "a.jsonl", "--mutating", "issue_refund", "--rule", "other",
                             cwd=self.root)
        self.assertEqual(code, 0)
        self.assertIn("added 0 episodes under other (1 were already there, under imported)", out)
        code, out, err = graft("status", cwd=self.root)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(graft("check", cwd=self.root)[0], 0)


if __name__ == "__main__":
    unittest.main()
