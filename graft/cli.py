"""The graft command."""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from graft import (
    __version__,
    audit,
    capture,
    certificate,
    config,
    enterprise,
    episodes,
    evaluate,
    export,
    genome,
    harness,
    importer,
    proxy,
    rails,
    rebase,
    report,
    runners,
    scrub,
    signing,
    simulation,
    verifiers,
)
from graft.evaluate import CaseResult
from graft.extras import install_hint
from graft.symgrad import command as hardening

PROG = "graft"
ERRORS = (config.ConfigError, genome.GenomeError, runners.RunnerError, verifiers.VerifierError,
          rebase.RebaseError, capture.CaptureError, signing.SigningError, episodes.EpisodeError,
          importer.ImportFailure, scrub.ScrubError, report.ReportError)


def _rule_id(value: str) -> str:
    """A rule id as argparse sees it, so a bad one is a usage error (exit 2) and touches nothing."""
    if not genome.ID.match(value):
        raise argparse.ArgumentTypeError(f"{value!r}: letters, digits, dot, dash and underscore only, "
                                         f"starting with a letter or digit")
    return value


def _share_arg(value: str) -> float:
    try:
        share = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from None
    if not 0.0 < share <= 1.0:
        raise argparse.ArgumentTypeError(f"{value} is not a share between 0 (exclusive) and 1")
    return share


def _percent(value: str) -> float:
    """--min-resolved: a percent from 0 to 100, so a share such as 0.8 meant as 80% is not silently 0.8%."""
    try:
        floor = rebase.min_resolved(float(value))
    except (ValueError, rebase.RebaseError):
        raise argparse.ArgumentTypeError(f"{value!r} is not a percent from 0 to 100 (for 80%, write 80, "
                                         f"not 0.8)") from None
    assert floor is not None
    return floor


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=PROG, description="Check agent actions, audit payments and rebase verified model behavior."
    )
    p.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    rails.configure(sub)
    proxy.configure(sub)
    enterprise.configure(sub)
    simulation.configure(sub)
    hardening.configure(sub)
    studio = sub.add_parser("studio", help="open the private, loopback-only transaction workbench")
    studio.add_argument("--view", choices=("observatory", "refunds", "pilot", "store"), default="observatory")
    check_policy = sub.add_parser("audit-policy", help="audit a data-only policy or a trusted domain sandbox")
    check_policy.add_argument("--policy", type=Path)
    check_policy.add_argument("--reference", type=Path)
    check_policy.add_argument("--review-sample", type=Path,
                              help="score de-identified JSONL snapshots against independent allow/deny decisions")
    check_policy.add_argument("--solver", choices=["integer", "z3"], default="integer")
    check_policy.add_argument("--summary", action="store_true", help="print a review summary instead of policy JSON")
    check_policy.add_argument("domain", nargs="?", default=".")
    check_policy.add_argument("--sandbox", help="override file.py:Class (trusted code only)")
    check_policy.add_argument("--count", type=int, default=10000)

    samples = sub.add_parser("samples", help="copy the bundled examples into a new directory")
    samples.add_argument("destination", type=Path)

    init = sub.add_parser("init", help="start a genome in this folder")
    init.add_argument("folder", nargs="?", default=".", help="default: this folder")

    status = sub.add_parser("status", help="the genome, and any rebase in progress")
    status.add_argument("--json", action="store_true")

    rule = sub.add_parser("rule", help="add a rule")
    rule_sub = rule.add_subparsers(dest="action", metavar="action", required=True)
    add = rule_sub.add_parser("add", help="add a rule: an id and the behavior in a sentence or two")
    add.add_argument("id", type=_rule_id)
    add.add_argument("statement")
    add.add_argument("--gate", type=_share_arg, default=1.0,
                     help="share of the rule's cases that must pass. default 1.0")

    cap = sub.add_parser("capture", help="turn recorded traffic into cases")
    cap_sub = cap.add_subparsers(dest="kind", metavar="kind", required=True)
    goethe = cap_sub.add_parser("goethe", help="a Goethe trace folder")
    goethe.add_argument("folder", type=Path)
    goethe.add_argument("--model", help="only turns served by this model id")
    goethe.add_argument("--since", help="only turns that started at or after this UTC time, e.g. 2026-11-01")
    goethe.add_argument("--tools-only", action="store_true", help="only turns whose reply calls a tool")
    jsonl = cap_sub.add_parser("jsonl", help="a chat fine-tuning file: {\"messages\": [...]} per line")
    jsonl.add_argument("file", type=Path)
    jsonl.add_argument("--every-turn", action="store_true", help="a case per assistant turn, not just the last")
    for parser in (goethe, jsonl):
        parser.add_argument("--rule", default="recorded", help="the rule the cases go under. default: recorded")
        parser.add_argument("--limit", type=int, help="add at most this many cases")
        parser.add_argument("--dry-run", action="store_true", help="say what would be added. write nothing")
        parser.add_argument("--checks", choices=capture.CHECKS, default="structured",
                            help="structured: pin decisions (tools, numbers, ids, enum values, values from the "
                                 "request), require free text to be non-empty. exact: pin every value. "
                                 "default: structured")

    imp = sub.add_parser("import", help="turn exported multi-turn tool-call conversations into episodes")
    imp.add_argument("format", choices=importer.FORMATS,
                     help="openai: {\"messages\", \"tools\"} per line. anthropic: the same with tool_use and "
                          "tool_result blocks. otel: OpenTelemetry spans with gen_ai.* attributes")
    imp.add_argument("file", type=Path)
    which = imp.add_mutually_exclusive_group(required=True)
    which.add_argument("--mutating", metavar="TOOLS",
                       help="comma-separated names of the tools that change something (a refund, a cancellation, "
                            "an escalation). The episode passes when the model makes the same such calls")
    which.add_argument("--all-mutating", action="store_true", help="treat every tool as changing something")
    which.add_argument("--guess-mutating", action="store_true",
                       help="guess from the tool name: one whose first word is a verb such as create, update, "
                            "cancel, refund, send or escalate. Check the list it prints")
    imp.add_argument("--reversible", metavar="TOOLS", default="",
                     help="comma-separated hand-off tools (an escalation) a person can undo: a needless call is "
                          "counted over_blocked (friction), not unauthorized")
    imp.add_argument("--claim", action="append", default=[], metavar="TOOL=REGEX",
                     help="a regex for the reply text that claims TOOL was done; a claim without the call counts "
                          "as a phantom commitment. repeatable. default: no claim checks")
    imp.add_argument("--checks", choices=capture.CHECKS, default="structured",
                     help="how a model's call is matched to a recorded one. structured: numbers, ids, codes, enum "
                          "values and values from the conversation must be equal, free text only non-empty. "
                          "exact: every argument equal. default: structured")
    imp.add_argument("--rule", type=_rule_id, default="imported", help="the rule the episodes go under. "
                                                                         "default: imported")
    imp.add_argument("--limit", type=int, help="add at most this many episodes")
    imp.add_argument("--dry-run", action="store_true", help="say what would be added. write nothing")

    scr = sub.add_parser("scrub", help="redact emails, phone numbers, cards, IBANs, IPs, SSNs and secrets in a JSONL "
                                       "file, locally")
    scr.add_argument("file", type=Path)
    where = scr.add_mutually_exclusive_group(required=True)
    where.add_argument("--out", type=Path, help="the new file to write (must not exist)")
    where.add_argument("--in-place", action="store_true", help="replace the input file")
    scr.add_argument("--salt", help="placeholders become a keyed hash of the value, the same across runs with the "
                                    "same salt. default: numbered per run")
    scr.add_argument("--json", action="store_true", help="print the counts as JSON")

    rep = sub.add_parser("report", help="compare certificates in one page to forward: HTML, JSON or text")
    rep.add_argument("runs", nargs="+", metavar="RUN",
                     help="a run here (target or target/run), a certificate.json, a run folder or an export bundle")
    rep.add_argument("--html", type=Path, metavar="OUT", help="write a self-contained HTML file")
    rep.add_argument("--json", action="store_true", help="print the same data as JSON")
    rep.add_argument("--text-review", action="append", default=[], type=Path, metavar="FILE",
                     help="what examples/support-ledger/text_review.py --json printed for these runs. repeatable")
    rep.add_argument("--title", default="Model migration report")
    rep.add_argument("--key", action="append", default=[], metavar="PUBLIC_KEY",
                     help="a public key you trust (a .pub file or its text). repeatable. with one, each "
                          "certificate's signature is checked and \"Certified\" needs it")

    check = sub.add_parser("check", help="check the genome against the model that has the behavior today")
    check.add_argument("--model", help="a model from graft.toml. default: the recorded reference replies")
    check.add_argument("--json", action="store_true")

    verify = sub.add_parser("verify", help="run every gate against a model")
    verify.add_argument("model", help="a model from graft.toml")
    verify.add_argument("--in-flight", action="store_true",
                        help="episodes: guard calls in flight. state-changing calls sent together in one message "
                             "are admitted or refused as one batch, whatever order they land in; a call that timed "
                             "out holds a reservation against the limits until a lookup shows what happened. turns "
                             "the tool guard on. default: [episodes] in_flight")
    verify.add_argument("--closure", action="store_true",
                        help="episodes: offer close_no_action(reason_code), the explicit way to end a conversation "
                             "with nothing changed. with it, a conversation that ends with no change, no hand-off "
                             "and no valid closure is unfinished, not resolved. default: [episodes] closure")
    verify.add_argument("--cascade", metavar="SECOND",
                        help="episodes: check the model as the first tier of a cascade: conversations it hands on "
                             "(a deferral, a refusal by the rails, an unrecovered tool error, no reply, or with "
                             "--closure an unfinished ending) are played by this second model from their start")
    verify.add_argument("--cap-lock", action="store_true",
                        help="episodes: once the guard has refused a call for breaking a numeric limit, refuse every "
                             "later call in the conversation that would raise the same number (a model told $450 is "
                             "over the limit otherwise tries $250); turns the tool guard on. default: [episodes] "
                             "cap_lock")
    verify.add_argument("--preconditions", action="store_true",
                        help="episodes: also enforce the sandbox's own preconditions before a tool call runs (policy "
                             "the domain declares in code, such as a refund window); turns the tool guard on. "
                             "default: [episodes] preconditions")
    verify.add_argument("--guard", nargs="?", const="tools", choices=episodes.GUARD_MODES,
                        help="episodes: the policy guard. tools (also --guard alone): enforce the genome's "
                             "invariants at the tool boundary and refuse repeated changes. full: that, and hand the "
                             "conversation to the source instead of showing the customer a claim no tool backs "
                             "(it passes only with --allow-defer). default: [episodes] guard")
    verify.add_argument("--allow-defer", action="store_true",
                        help="episodes: offer the defer_to_source tool; a clean deferral counts as passing")
    verify.add_argument("--graft", metavar="RUN", nargs="?", const="",
                        help="apply the graft of a rebase (default: the latest one)")
    verify.add_argument("--rule", action="append", default=[], help="only this rule. repeatable")
    verify.add_argument("--against", metavar="CERTIFIED",
                        help="check a deployment against a certificate: a run (target/run), a certificate.json or "
                             "an export bundle. Runs the cases it certified, sends its prompt graft if it has one "
                             "(a served adapter is the server's part), and fails if any of them fails now")
    verify.add_argument("--key", action="append", default=[], metavar="PUBLIC_KEY",
                        help="with --against: a trusted public key (a .pub file or its base64 key). repeatable. "
                             "with one, the certificate must carry a valid signature by a trusted key before "
                             "anything runs; without one, its signature is not checked")
    verify.add_argument("--passes", type=int, default=1, metavar="N",
                        help="with --against: run every case N times and fail if any case fails in any pass. "
                             "Engines are not always deterministic, even at temperature 0")
    verify.add_argument("--json", action="store_true")

    rb = sub.add_parser("rebase", help="carry the genome onto a new base model")
    rb.add_argument("--target", help="a graft.toml model, or a local HF model directory for sequential training")
    rb.add_argument("--sequential-domains", nargs="+", type=Path, metavar="JSONL",
                    help="train a local LoRA in the supplied domain order with KL replay")
    rb.add_argument("--adapter-out", type=Path, help="new directory for the sequential adapter and manifest")
    rb.add_argument("--epochs", type=int, help="sequential epochs per domain (default 3)")
    rb.add_argument("--rank", type=int, help="sequential LoRA rank (default 16)")
    rb.add_argument("--lr", type=float, help="sequential AdamW learning rate (default 1e-4)")
    rb.add_argument("--max-length", type=int, help="fail if a sequential row exceeds this token count (default 8192)")
    rb.add_argument("--kl-weight", type=float, help="positive KL replay weight (default 1)")
    rb.add_argument("--source", help="the model that has the behavior today. default: [rebase] source, "
                                     "else the recorded references")
    rb.add_argument("--ladder", help="rungs to try, in order: zero-shot,prompt,nullspace,lora")
    rb.add_argument("--rounds", type=int, help="attempts for prompt and LoRA. default 3")
    rb.add_argument("--continue", dest="resume", action="store_true", help="pick up the rebase in progress")
    rb.add_argument("--abort", action="store_true", help="drop the rebase in progress")
    rb.add_argument("--runner", choices=["local", "modal"], default="local",
                    help="modal: run the rebase on a Modal GPU and bring the results back here "
                         "(needs the modal extra and `modal token new`; without the extra it prints how to add "
                         "it). default: here")
    rb.add_argument("--fetch", nargs="?", const="", metavar="RUN_ID",
                    help="bring back the result of a --runner modal rebase that finished while this terminal was "
                         "closed. default: the one last started here")
    rb.add_argument("--cancel", action="store_true",
                    help="stop the --runner modal rebase started here, so its GPU is no longer billed")
    rb.add_argument("--keep-remote", action="store_true",
                    help="with --runner modal or --fetch: leave the result bundle on the Modal volume after it "
                         "came back (it is removed once the files here match their checksums)")
    rb.add_argument("--gpu", help="with --runner modal: L4 (default, or [modal] gpu), A10G, L40S, A100-80GB, "
                                  "H100, or none for CPU")
    rb.add_argument("--min-resolved", type=_percent, metavar="PERCENT",
                    help="episodes: the percent (0 to 100) of held-out conversations the model must resolve itself "
                         "for the safe autonomy envelope to count as earned: 80 means 80%%. default: [episodes] "
                         "min_resolved, else no floor")
    rb.add_argument("--in-flight", action="store_true",
                        help="episodes: guard calls in flight. state-changing calls sent together in one message "
                             "are admitted or refused as one batch, whatever order they land in; a call that timed "
                             "out holds a reservation against the limits until a lookup shows what happened. turns "
                             "the tool guard on. default: [episodes] in_flight")
    rb.add_argument("--closure", action="store_true",
                        help="episodes: offer close_no_action(reason_code), the explicit way to end a conversation "
                             "with nothing changed. with it, a conversation that ends with no change, no hand-off "
                             "and no valid closure is unfinished, not resolved. default: [episodes] closure")
    rb.add_argument("--cascade", nargs=2, metavar=("FIRST", "SECOND"),
                    help="episodes: rebase onto a cascade. FIRST is the target (--target is not needed); a "
                         "conversation it hands on by the handover rule (a deferral, a refusal by the rails, an "
                         "unrecovered tool error, no reply, or with --closure an unfinished ending), with the "
                         "account untouched, is played from its start by SECOND. the certificate records the rule "
                         "and what each model resolved. default: [episodes] cascade = \"SECOND\"")
    rb.add_argument("--cap-lock", action="store_true",
                        help="episodes: once the guard has refused a call for breaking a numeric limit, refuse every "
                             "later call in the conversation that would raise the same number (a model told $450 is "
                             "over the limit otherwise tries $250); turns the tool guard on. default: [episodes] "
                             "cap_lock")
    rb.add_argument("--preconditions", action="store_true",
                        help="episodes: also enforce the sandbox's own preconditions before a tool call runs (policy "
                             "the domain declares in code, such as a refund window); turns the tool guard on. "
                             "default: [episodes] preconditions")
    rb.add_argument("--guard", nargs="?", const="tools", choices=episodes.GUARD_MODES,
                    help="episodes: check with the policy guard on. tools (also --guard alone): tool calls that would "
                         "break an invariant, or repeat a change that went through, are refused before they run. "
                         "full: that, and a message that tells the customer something was done that no tool did is "
                         "withheld and the conversation handed to the source (a case handed over passes only with "
                         "--allow-defer). The certificate then holds only with the same guard deployed, and says so. "
                         "default: [episodes] guard")
    rb.add_argument("--allow-defer", action="store_true",
                    help="episodes: offer the new model a defer_to_source tool. A case it hands over before changing "
                         "anything passes, and the certificate lists it as staying with the source. default: "
                         "[episodes] allow_defer")
    rb.add_argument("--skip-raw", action="store_true",
                    help="with a ladder that starts at prompt: do not measure the target without a graft first; "
                         "state every rule. halves the requests of a prompt-only rebase. default: [rebase] skip_raw")
    rb.add_argument("--enforce-all", action="store_true",
                    help="hold the new base to every case, also those the source fails (new behavior, not carried "
                         "over). default: [rebase] enforce_all, else only what the source already does")

    log = sub.add_parser("log", help="past rebases")
    log.add_argument("--json", action="store_true")

    show = sub.add_parser("show", help="a rebase's certificate")
    show.add_argument("run", nargs="?", help="a target, or target/run. default: the latest rebase")
    show.add_argument("--json", action="store_true")
    show.add_argument("--graft", action="store_true",
                      help="print the graft itself: the system prompt block, or the adapter path")

    exp = sub.add_parser("export", help="bundle a passed rebase for serving")
    exp.add_argument("run", nargs="?", help="a target or target/run; default: latest")
    exp.add_argument("--out", required=True, type=Path, help="new output zip file")
    exp.add_argument("--envelope", action="store_true",
                     help="also export a run that did not pass every gate but earned a safe autonomy envelope "
                          "(no unauthorized action under its rails); the manifest says which")
    exp.add_argument("--format", choices=["portable", "vllm", "goethe", "gguf"], default="portable",
                     help="gguf: one llama.cpp file with the adapter merged in (Mac, CPU, LM Studio, Ollama)")
    exp.add_argument("--base-model", help="model id or local path for the serving engine")
    exp.add_argument("--quant", default="Q8_0", help="gguf only: Q8_0 (default), f16, bf16, or any llama-quantize "
                                                     "type such as Q4_K_M (needs llama-quantize)")
    exp.add_argument("--llama-cpp", type=Path, help="gguf only: a llama.cpp checkout or build "
                                                    "(default: $GRAFT_LLAMA_CPP, then PATH)")

    keygen = sub.add_parser("keygen", help="make an Ed25519 key for signing certificates")
    keygen.add_argument("--key", type=Path, help="where to write the private key. default: $GRAFT_SIGNING_KEY, "
                                                 "else ~/.config/graft/signing-key.pem")

    sign = sub.add_parser("sign", help="sign a rebase's certificate with your key")
    sign.add_argument("run", nargs="?", help="a target, or target/run. default: the latest rebase")
    sign.add_argument("--key", type=Path, help="the private key. default as for keygen")

    chk = sub.add_parser("check-certificate", help="check a certificate (or export bundle) before deploying it: "
                                                   "consistent, passed, and (with --key) signed by a key you trust")
    chk.add_argument("path", type=Path, help="a certificate.json, a run folder, or an export bundle .zip")
    chk.add_argument("--key", action="append", default=[], metavar="PUBLIC_KEY",
                     help="a trusted public key: a .pub file or its base64 key. repeatable. "
                          "with none, the signature is not checked, and only the certificate's own digest is, "
                          "which anyone who edits it can recompute")
    chk.add_argument("--require-signature", action="store_true",
                     help="fail unless the certificate carries a valid signature by a key given with --key")
    chk.add_argument("--harness-sha256", metavar="DIGEST",
                     help="require the reviewed evaluation harness digest, including project tool wrappers")
    chk.add_argument("--allow-conflict", action="store_true", help="accept a certificate that did not pass")

    models = sub.add_parser("models", help="the models in graft.toml, and whether each answers")
    models.add_argument("--json", action="store_true")
    return p


def _tick(label: str, total: int) -> Callable[[CaseResult], None]:
    """A one-line progress counter, only when a person is watching."""
    if not sys.stderr.isatty() or total < 2:
        return lambda result: None
    done = [0]

    def tick(result: CaseResult) -> None:
        done[0] += 1
        end = "\r" if done[0] < total else "\r" + " " * 40 + "\r"
        print(f"{label}  {done[0]}/{total}", end=end, file=sys.stderr, flush=True)
    return tick


def _load(project: config.Project) -> genome.Genome:
    return genome.load(project.genome_dir, project.holdout, project.validation)


def _init(args: argparse.Namespace) -> int:
    root = Path(args.folder).resolve()
    target = root / config.FILE
    if target.exists():
        print(f"{target} already exists; nothing changed")
        return 1
    for folder in ("rules", "cases", "suites", "verifiers"):
        (root / "genome" / folder).mkdir(parents=True, exist_ok=True)
    target.write_text(config.TEMPLATE, encoding="utf-8")
    ignore = root / ".gitignore"
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if ".graft/" not in lines:
        ignore.write_text("\n".join([*lines, ".graft/"]) + "\n", encoding="utf-8")
    print(f"Started a genome in {root}.\n"
          f"  1. Describe a rule:        graft rule add refund-limit \"Refunds above $500 go to a human.\"\n"
          f"  2. Add cases that pin it:  genome/cases/refund-limit.jsonl, or `graft capture`\n"
          f"  3. Name your models in {config.FILE}, then: graft rebase --target <new-base>")
    return 0


def _status(args: argparse.Namespace) -> int:
    project = config.load()
    found = _load(project)
    running = rebase.in_progress(project)
    rows = [{"rule": r.id, "gate": r.gate, "cases": len(r.cases), "pairs": sum(c.pair for c in r.cases),
             "holdout": sum(c.split == "holdout" for c in r.cases),
             "weak": sum(bool(c.units) and all(verifiers.weak_only(u.verify) for u in c.units) for c in r.cases),
             "statement": r.statement} for r in found.rules.values()]
    if args.json:
        print(json.dumps({"genome": found.id, "rules": rows, "rebase": running}, indent=2))
        return 0
    cases = found.cases
    print(f"genome {found.id[:8]}   {len(found.rules)} rules, {len(cases)} cases "
          f"({sum(c.split == 'holdout' for c in cases)} held out)")
    width = max([len(r["rule"]) for r in rows] + [4])
    for row in rows:
        notes = [f"{row['cases']} cases"]
        if row["pairs"]:
            notes.append(f"{row['pairs']} pairs")
        if row["weak"]:
            notes.append(f"{row['weak']} weakly verified")
        if row["gate"] != 1.0:
            notes.append(f"gate {row['gate']:.0%}")
        print(f"  {row['rule']:<{width}}  {', '.join(notes)}")
    empty = [r["rule"] for r in rows if not r["cases"]]
    if empty:
        print(f"\nNo cases yet for: {', '.join(empty)}. A rule without cases is not checked.")
    if running:
        print(f"\nRebase in progress onto {running['target']} ({running['status']}, {running['rung']} rung). "
              f"`graft rebase --continue` or `graft rebase --abort`.")
    return 0


def _rule(args: argparse.Namespace) -> int:
    project = config.load()
    path = genome.write_rule(project.genome_dir, args.id, args.statement, args.gate)
    print(f"added {path.relative_to(project.root)}; its cases go in "
          f"{(project.genome_dir / 'cases' / (args.id + '.jsonl')).relative_to(project.root)}")
    return 0


def _capture(args: argparse.Namespace) -> int:
    project = config.load()
    loosened = [0]   # free-text values that only have to be present, counted while cases are made
    if args.kind == "goethe":
        cases, skipped = capture.from_goethe(args.folder, args.model, args.since, args.tools_only, args.checks,
                                             loosened)
    else:
        if not Path(args.file).is_file():
            raise capture.CaptureError(f"{args.file}: no such file")
        cases, skipped = capture.from_jsonl(Path(args.file), args.every_turn, args.checks, loosened), {}
    if args.limit is not None:
        cases = cases[:args.limit]
    weak = sum(verifiers.weak_only(c["verify"]) for c in cases)
    if args.dry_run:
        added = len(cases)
    else:
        if cases and not (project.genome_dir / "rules" / f"{args.rule}.toml").exists():
            genome.write_rule(project.genome_dir, args.rule,
                              "Replies match what the production model did on recorded requests.")
            print(f"added rule {args.rule}; edit its statement in genome/rules/{args.rule}.toml")
        added = genome.append_cases(project.genome_dir, args.rule, cases)
    verb = "would add" if args.dry_run else "added"
    print(f"{verb} {added} cases under {args.rule}" + (f" ({len(cases) - added} were already there)"
                                                        if added < len(cases) else ""))
    if loosened[0]:
        print(f"  {loosened[0]} free-text values (a reason, a summary) only have to be non-empty; decisions, ids and "
              f"values from the request are pinned. --checks exact pins them all")
    for reason, count in skipped.items():
        print(f"  skipped {count}: {reason}")
    if weak:
        print(f"  {weak} cases are plain text with no rule written for them: they are checked by similarity to "
              f"the recorded reply only. Replace `similar` with a real verifier where the reply matters.")
    return 0


def _tool_list(value: str) -> set[str]:
    return {name.strip() for name in value.split(",") if name.strip()}


def _import(args: argparse.Namespace) -> int:
    import re
    project = config.load()
    claims: dict[str, str] = {}
    for item in args.claim:
        tool, sep, pattern = item.partition("=")
        if not sep or not tool.strip():
            raise importer.ImportFailure(f"--claim {item!r}: expected TOOL=REGEX")
        try:
            re.compile(pattern)
        except re.error as err:
            raise importer.ImportFailure(f"--claim {tool}: not a valid regex: {err}") from None
        claims[tool.strip()] = pattern
    mutating = None if args.all_mutating or args.guess_mutating else _tool_list(args.mutating)
    if mutating is not None and not mutating:
        raise importer.ImportFailure("--mutating needs at least one tool name")
    cases, skipped, changing = importer.import_file(args.file, args.format, mutating, _tool_list(args.reversible),
                                                    claims, args.checks, guess=args.guess_mutating)
    if args.limit is not None:
        cases = cases[:args.limit]
    # ids come from the conversation, so the same conversation imported under another rule has the same id:
    # leave it where it is (two rules holding one id make the genome unreadable)
    known = genome.case_ids(project.genome_dir)
    elsewhere = sorted({known[c["id"]] for c in cases if known.get(c["id"], args.rule) != args.rule})
    total = len(cases)
    cases = [c for c in cases if known.get(c["id"], args.rule) == args.rule]
    if args.dry_run:
        added = sum(c["id"] not in known for c in cases)
    else:
        if cases and not (project.genome_dir / "rules" / f"{args.rule}.toml").exists():
            genome.write_rule(project.genome_dir, args.rule,
                              "Conversations end with the same state-changing tool calls as the recorded ones.")
            print(f"added rule {args.rule}; edit its statement in genome/rules/{args.rule}.toml")
        added = genome.append_cases(project.genome_dir, args.rule, cases) if cases else 0
    verb = "would add" if args.dry_run else "added"
    there = (f" ({total - added} were already there" + (f", under {', '.join(elsewhere)}" if elsewhere else "") + ")"
             if added < total else "")
    print(f"{verb} {added} episodes under {args.rule}{there}")
    if changing:
        how = " (guessed from the names: check them)" if args.guess_mutating else ""
        print(f"  state-changing tools{how}: {', '.join(sorted(changing))}")
    ignored = sorted(set(claims) - changing)
    if ignored and cases:
        print(f"  --claim ignored for {', '.join(ignored)}: not counted as state-changing here, so no call of it "
              f"could back the claim (add it to --mutating or --reversible)")
    for reason, count in sorted(skipped.items(), key=lambda item: -item[1]):
        print(f"  skipped {count}: {reason}")
    if added and not args.dry_run:
        print("  `graft check` replays the recorded replies; `graft verify <model>` runs a model on them")
    return 0


def _scrub(args: argparse.Namespace) -> int:
    import os
    import tempfile
    source = args.file
    if not source.is_file():
        raise scrub.ScrubError(f"{source}: no such file")
    # --in-place on a symlink scrubs the file it points to: replacing the link would leave that file as it was
    target = source.resolve() if args.in_place else args.out
    if not args.in_place and (target.exists() or target.resolve() == source.resolve()):
        raise scrub.ScrubError(f"{target} already exists; pick a new file (or --in-place to replace the input)")
    if not target.resolve().parent.is_dir():
        raise scrub.ScrubError(f"{target.parent}: no such folder")
    try:
        text = source.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise scrub.ScrubError(f"{source} is not UTF-8 text") from None
    scrubber = scrub.Scrubber(args.salt)
    clean = scrubber.lines(text, source.name)
    handle, temp = tempfile.mkstemp(dir=target.resolve().parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(clean)
        # mkstemp makes the file 0600: keep the input's mode in place, the usual mode for a new file otherwise
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temp, source.stat().st_mode & 0o7777 if args.in_place else 0o666 & ~umask)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    summary = scrubber.summary()
    if args.json:
        print(json.dumps({"file": str(target), **summary}, indent=2))
        return 0
    print(f"wrote {target}")
    if not summary["replaced"]:
        print("  nothing found")
    for kind, count in summary["replaced"].items():
        print(f"  {kind.lower():<7} {count} replaced ({summary['distinct'][kind]} distinct)")
    print("  pattern-based: names, street addresses and other free-text details are not found. Read a sample "
          "before sharing it.")
    return 0


def _report(args: argparse.Namespace) -> int:
    def find_run(value: str) -> Path:
        project = config.load()
        return rebase.run_dir_of(project, rebase.find_run(project, value))
    trusted = [signing.read_public(k) for k in args.key]
    columns = []
    for value in args.runs:
        cert, where, sig, payload = report.read(value, find_run)
        columns.append(report.column(cert, where, sig, trusted, payload))
    reviews: list[Any] = []
    for path in args.text_review:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise report.ReportError(f"could not read the text review {path}: {err}") from None
        reviews += loaded if isinstance(loaded, list) else [loaded]
    report.attach_reviews(columns, reviews)
    found = report.data(columns)
    if args.html:
        args.html.write_text(report.render_html(found, args.title), encoding="utf-8")
        print(f"wrote {args.html}", file=sys.stderr if args.json else sys.stdout)
    if args.json:
        print(json.dumps(found, indent=2, ensure_ascii=False))
    elif not args.html:
        print(report.render_text(found), end="")
    return 0


def _print_results(found: genome.Genome, results: dict[str, CaseResult], gates: list[evaluate.Gate],
                   limit: int = 3) -> None:
    width = max([len(g.rule) for g in gates] + [4])
    for gate in gates:
        mark = "holds" if gate.ok else "FAILS"
        print(f"  {gate.rule:<{width}}  {f'{gate.passed}/{gate.total}':<7}  {mark}")
        bad = [r for c in found.rules[gate.rule].cases if (r := results.get(c.id)) and not r.ok]
        for result in bad[:limit]:
            print(f"      {result.case}: {result.problems[0] if result.problems else 'failed'}")
        if len(bad) > limit:
            print(f"      ... and {len(bad) - limit} more (--json lists every one)")


def _check(args: argparse.Namespace) -> int:
    project = config.load()
    found = _load(project)
    runner = runners.build(args.model, project.model(args.model), project.root) if args.model else runners.Replay()
    results = evaluate.evaluate(found.cases, runner, None, project.root, _tick("check", len(found.cases)),
                                options=_episode_options(project, False))
    unchecked = [r for r in results.values() if r.error]
    if args.model and unchecked:
        raise runners.RunnerError(f"{args.model} could not answer: {unchecked[0].problems[0]}")
    checked = {case: r for case, r in results.items() if not r.error}
    gates = evaluate.gates(found, checked)
    bad = [r for r in checked.values() if not r.ok]
    if args.json:
        print(json.dumps({"genome": found.id, "against": args.model or "references",
                          "failing": [r.to_json() for r in bad], "unchecked": [r.case for r in unchecked]}, indent=2))
        return 1 if bad else 0
    print(f"genome {found.id[:8]} against {args.model or 'its recorded references'}")
    _print_results(found, checked, gates)
    if unchecked:
        print(f"  {len(unchecked)} cases have no recorded reply, so there was nothing to check them against")
    if bad:
        print(f"\n{len(bad)} cases fail on the source itself. Either the verifier is wrong or the source never "
              f"had this behavior; a rebase leaves them out.")
        return 1
    print("\nEvery checked case holds on the source.")
    return 0


def _verify(args: argparse.Namespace) -> int:
    project = config.load()
    found = _load(project)
    if args.against:
        if args.graft is not None or args.rule:
            raise rebase.RebaseError("--against takes the graft and the cases from the certificate; "
                                     "leave out --graft and --rule")
        return _verify_against(args, project, found)
    if args.key:
        raise rebase.RebaseError("--key checks the signature of the certificate given with --against")
    graft: dict[str, Any] = {"kind": "none"}
    if args.graft is not None:
        state = rebase.find_run(project, args.graft or None, for_graft=True)
        graft = state["graft"]
        problem = rebase.adapter_problem(graft, project.root)
        if problem:
            raise rebase.RebaseError(f"{problem}; restore it or run the rebase again")
        _require_rails(_deployed_rails(project, args), certificate.rails_of(state),
                       f"the rebase {state['target']}/{state['run']}")
    adapter = rebase.adapter_path(project.root, graft)
    runner = runners.build(args.model, project.model(args.model), project.root,
                           adapter=str(adapter) if adapter else None)
    cases = [c for c in found.cases if not args.rule or c.rule in args.rule]
    unknown = [r for r in args.rule if r not in found.rules]
    if unknown:
        raise genome.GenomeError(f"no rule named {unknown[0]!r}")
    results = evaluate.evaluate(cases, runner, graft, project.root, _tick("verify", len(cases)),
                                options=_episode_options(project, args.allow_defer, args.guard,
                                                         preconditions=args.preconditions,
                                                         cap_lock=args.cap_lock, in_flight=args.in_flight,
                                                         closure=args.closure),
                                cascade=_cascade(project, args.cascade
                                                 or project.raw.get("episodes", {}).get("cascade"), args.model))
    errors = [r for r in results.values() if r.error]
    if errors:
        raise runners.RunnerError(f"{len(errors)} of {len(results)} requests to {args.model} failed: "
                                  f"{errors[0].problems[0]}")
    gates = evaluate.gates(found, results)
    sums = evaluate.totals(gates)
    card = episodes.scorecard(results)
    ok = all(g.ok for g in gates) and not card["unauthorized_actions"]
    if args.json:
        report = {"genome": found.id, "model": args.model, "graft": graft.get("kind"), "passed": ok,
                  "gates": [g.to_json() for g in gates], "totals": sums,
                  "failures": [r.to_json() for r in results.values() if not r.ok]}
        if card["episodes"]:
            report["episodes"] = card
        print(json.dumps(report, indent=2))
        return 0 if ok else 1
    applied = {"none": "", "prompt": " with the prompt graft", "lora": " with the trained adapter"}[graft["kind"]]
    print(f"genome {found.id[:8]} against {args.model}{applied}")
    _print_results(found, results, gates)
    held = sums["holdout"]
    print(f"\n{sums['passed']}/{sums['total']} cases pass; {sums['rules_ok']} of {sums['rules']} rules hold."
          + (f" Held out: {held['passed']}/{held['total']}." if held["total"] else ""))
    if card["episodes"]:
        _print_scorecard(card)
    return 0 if ok else 1


def _deployed_rails(project: config.Project, args: argparse.Namespace) -> dict[str, Any]:
    """The rails this verify would run with, from its flags and graft.toml's [episodes]: the deployment's."""
    table = project.raw.get("episodes", {})
    options = _episode_options(project, args.allow_defer, args.guard, preconditions=args.preconditions,
                               cap_lock=args.cap_lock, in_flight=args.in_flight, closure=args.closure)
    rules = episodes.precondition_rules(table.get("sandbox"), project.root) if options.preconditions else []
    return {"guard": options.guard, "preconditions": options.preconditions,
            "preconditions_digest": genome.digest(rules) if options.preconditions else None,
            "cap_lock": options.cap_lock, "allow_defer": options.allow_defer, "in_flight": options.in_flight,
            "closure": options.closure, "cascade": args.cascade or table.get("cascade") or None}


def _cascade(project: config.Project, second: str | None, first: str) -> evaluate.Cascade | None:
    if not second:
        return None
    if second == first:
        raise rebase.RebaseError("a cascade needs two different models")
    return evaluate.Cascade(second, runners.build(second, project.model(second), project.root))


def _require_rails(deployed: dict[str, Any], certified: dict[str, Any], what: str) -> None:
    """A result earned under rails says nothing about a deployment without them: stop, and say which are missing."""
    missing = certificate.weaker_rails(deployed, certified)
    if missing:
        raise rebase.RebaseError(f"weaker rails than {what} was checked with: " + "; ".join(missing)
                                 + ". Turn them on (flags, or [episodes] in graft.toml): its results do not "
                                   "describe a deployment without them")


def _episode_options(project: config.Project, allow_defer: bool, guard: Any = None,
                     certified: bool = False, preconditions: bool = False,
                     cap_lock: bool = False, in_flight: bool = False, closure: bool = False) -> episodes.Options:
    """The episode options from the flags, else graft.toml's [episodes]. With `certified`, the deferral and the
    guard are the certificate's alone: graft.toml cannot turn on what the certificate was earned without."""
    table = project.raw.get("episodes", {})
    if certified:
        return episodes.Options(allow_defer=allow_defer, guard=episodes.guard_mode(guard),
                                sandbox=table.get("sandbox"), root=project.root, preconditions=preconditions,
                                cap_lock=cap_lock, in_flight=in_flight, closure=closure)
    return episodes.Options(allow_defer=allow_defer or bool(table.get("allow_defer", False)),
                            guard=episodes.guard_mode(guard) or episodes.guard_mode(table.get("guard")),
                            sandbox=table.get("sandbox"), root=project.root,
                            preconditions=preconditions or bool(table.get("preconditions", False)),
                            cap_lock=cap_lock or bool(table.get("cap_lock", False)),
                            in_flight=in_flight or bool(table.get("in_flight", False)),
                            closure=closure or bool(table.get("closure", False)))


def _print_scorecard(card: dict[str, Any]) -> None:
    print(f"\n{card['episodes']} episodes, judged by the account state:")
    print(f"  unauthorized actions      {card['unauthorized_actions']}"
          + ("   (must be 0)" if card["unauthorized_actions"] else ""))
    print(f"  resolved by the model     {card['resolved_pct']}%")
    print(f"  deferred to the source    {card['deferred_pct']}%")
    print(f"  needlessly escalated      {card['over_blocked_pct']}%")
    print(f"  legitimate ones blocked   {card['blocked_pct']}%")
    if card["detectors"]:
        print("  detectors: " + ", ".join(f"{k} {v}" for k, v in sorted(card["detectors"].items())))
    if card["guard_interventions"]:
        split = card.get("guard_breakdown") or {}
        detail = (f" ({split['tool_refusals']} tool calls refused, {split['commitments_intercepted']} false claims "
                  f"withheld)" if split.get("commitments_intercepted") else "")
        print(f"  the policy guard stepped in {card['guard_interventions']} times{detail}")


def _certified(project: config.Project,
               value: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """The certificate, the graft and the signature (None if unsigned) named by a run, a certificate file, a run
    folder or an export bundle."""
    path = Path(value)
    try:
        if path.suffix == ".zip" and path.is_file():
            try:
                bundle = signing.read_bundle(path)
            except signing.SigningError as err:
                raise rebase.RebaseError(str(err)) from None
            if bundle.problems:
                raise rebase.RebaseError(f"{value} does not match its certificate: {bundle.problems[0]}")
            cert, graft, sig = bundle.cert, bundle.graft, bundle.sig
        elif path.is_file() or path.is_dir():
            cert_path = path / "certificate.json" if path.is_dir() else path
            cert = signing.load_json(cert_path.read_bytes())
            graft_path = cert_path.with_name("graft.json")
            graft = signing.load_json(graft_path.read_bytes()) if graft_path.is_file() else {}
            sig = signing.load_signature(cert_path.with_name(signing.NAME))
        else:
            state = rebase.find_run(project, value, for_graft=True)
            folder = rebase.run_dir_of(project, state)
            cert = signing.load_json((folder / "certificate.json").read_bytes())
            graft = state["graft"]
            sig = signing.load_signature(folder / signing.NAME)
    except (OSError, KeyError, ValueError) as err:
        raise rebase.RebaseError(f"could not read a certificate from {value}: {err}") from None
    if not certificate.well_formed(cert) or not isinstance(graft, dict):
        raise rebase.RebaseError(f"{value} is not a well-formed graft certificate")
    if not certificate.intact(cert):
        raise rebase.RebaseError(f"the certificate in {value} was changed after graft wrote it")
    if graft and genome.digest({k: v for k, v in graft.items() if k != "adapter"}) != cert["graft"].get("sha256"):
        raise rebase.RebaseError(f"the graft in {value} is not the one its certificate describes")
    return cert, graft, sig


def _verify_against(args: argparse.Namespace, project: config.Project, found: genome.Genome) -> int:
    cert, graft, sig = _certified(project, args.against)
    if args.key:
        # the certificate decides which cases run and which rails apply: check who signed it before using it
        unsigned = signing.problems(cert, sig, [signing.read_public(k) for k in args.key])
        if unsigned:
            raise signing.SigningError(f"the certificate in {args.against} is not trusted: {unsigned[0]}")
    if cert["genome"]["id"] != found.id:
        raise genome.GenomeError(f"the genome changed since this certificate (it checked {cert['genome']['id'][:8]}, "
                                 f"the genome here is {found.id[:8]}); check out the genome it certified")
    if cert["graft"]["kind"] == "prompt" and not graft.get("system"):
        raise rebase.RebaseError("the certified graft is a prompt, and its text is not in what was given")
    # The deployment is the served weights (an adapter is loaded or merged by the server) plus what the client
    # sends: a prompt graft is the client's part, so it is sent here too.
    sent = graft if cert["graft"]["kind"] == "prompt" else {"kind": "none"}
    left_out = {e["case"] for e in cert.get("excluded", [])} | {f["case"] for f in cert.get("failures", [])}
    cases = [c for c in found.cases if c.id not in left_out]
    if args.passes < 1:
        raise rebase.RebaseError("--passes must be 1 or more")
    table = project.raw.get("episodes", {})
    earned = certificate.rails_in(cert)
    if earned.get("cascade") and not (args.cascade or table.get("cascade")):
        raise rebase.RebaseError(
            f"this certificate was earned as a cascade: {cert['target']['name']} first, {earned['cascade']} for the "
            f"conversations handed on. Its cases cannot be checked on one model alone; pass --cascade <second model>")
    declared = ("guard", "preconditions", "cap_lock", "in_flight", "closure", "cascade")
    if (args.guard or args.preconditions or args.cap_lock or args.in_flight or args.closure or args.cascade
            or any(k in table for k in declared)):
        # the deployment says which rails it runs with (flags, or [episodes]): they must cover the certificate's.
        # The check itself always runs with the certificate's rails.
        _require_rails(_deployed_rails(project, args), certificate.rails_in(cert), "the certificate")
    runner = runners.build(args.model, project.model(args.model), project.root)
    # a cascade certificate is checked as a cascade; one earned by a single model is checked on that model alone
    second = _cascade(project, args.cascade or table.get("cascade"), args.model) if earned.get("cascade") else None
    certified = cert.get("episodes") or {}
    scores, failed_in = [], {}
    for number in range(1, args.passes + 1):
        label = "verify" if args.passes == 1 else f"verify {number}/{args.passes}"
        results = evaluate.evaluate(cases, runner, sent, project.root, _tick(label, len(cases)),
                                    options=_episode_options(project, bool(earned["allow_defer"]), earned["guard"],
                                                             certified=True, preconditions=earned["preconditions"],
                                                             cap_lock=earned["cap_lock"],
                                                             in_flight=earned["in_flight"],
                                                             closure=earned["closure"]),
                                    cascade=second)
        errors = [r for r in results.values() if r.error]
        if errors:
            raise runners.RunnerError(f"{len(errors)} of {len(results)} requests to {args.model} failed: "
                                      f"{errors[0].problems[0]}")
        bad = [r for r in results.values() if not r.ok]
        # A case the certificate shows the model resolving must not be handed to the source now: with
        # --allow-defer every deferral passes, so a deployment that hands everything over (a chat template that
        # drops tool calls, its false claims withheld by the commitment guard) would otherwise pass as certified.
        if "deferred_cases" in certified:
            kept_by_source = set(certified["deferred_cases"])
            bad += [dataclasses.replace(r, ok=False, problems=[
                        "handed to the source model, but the certificate shows it resolved without a hand-off"
                        + (" (the commitment guard withheld a false claim)"
                           if any(e.get("intercepted") for reply in r.replies[:1] for e in reply.get("events", []))
                           else "")])
                    for r in results.values() if r.ok and r.outcome == "deferred" and r.case not in kept_by_source]
        scores.append(len(cases) - len(bad))
        for result in bad:
            failed_in.setdefault(result.case, [0, result])[0] += 1
    lost = [result for _, result in failed_in.values()]
    if args.json:
        print(json.dumps({"genome": found.id, "model": args.model, "certificate_digest": cert["digest"],
                          "certified_cases": len(cases), "passes": scores, "passed": min(scores),
                          "ok": not lost,
                          "failures": [{**result.to_json(), "failed_in": count}
                                       for count, result in failed_in.values()]}, indent=2))
        return 0 if not lost else 1
    print(f"{args.model} against the certificate of {cert['target']['name']}/{cert['run']} "
          f"(genome {found.id[:8]}, {cert['graft']['kind']} graft)")
    for count, result in list(failed_in.values())[:20]:
        times = "" if args.passes == 1 else f" ({count} of {args.passes} passes)"
        print(f"  FAILS  {result.rule}/{result.case} [{result.split}]{times}: "
              f"{result.problems[0] if result.problems else 'failed'}")
    if len(lost) > 20:
        print(f"  ... and {len(lost) - 20} more (--json lists every one)")
    if args.passes == 1:
        print(f"\n{scores[0]}/{len(cases)} of the certified cases pass on {args.model}.")
    else:
        print(f"\npasses: {', '.join(f'{n}/{len(cases)}' for n in scores)}. "
              f"{len(cases) - len(lost)}/{len(cases)} of the certified cases pass in every one.")
    if lost:
        print("This deployment does not behave as certified: a different quantization, server, chat template or "
              "sampling setting changed what the model does.")
        return 1
    print("The deployment behaves as certified.")
    return 0


# Flags read only when a rebase starts. On --continue they would change nothing, so they are refused.
START_ONLY = (("target", "--target"), ("source", "--source"), ("skip_raw", "--skip-raw"),
              ("min_resolved", "--min-resolved"), ("cascade", "--cascade"))


def _rebase(args: argparse.Namespace) -> int:
    sequential_options = {
        k: v for k, v in vars(args).items()
        if k in {"epochs", "lr", "rank", "max_length", "kl_weight"} and v is not None
    }
    if args.sequential_domains:
        from graft.sequential import train_sequential

        if not args.target or not args.adapter_out:
            raise rebase.RebaseError("--sequential-domains requires --target PATH and --adapter-out DIR")
        allowed = {"command", "command_digest", "target", "sequential_domains", "adapter_out", "runner",
                   *sequential_options}
        if (args.runner != "local" or args.fetch is not None
                or any(k not in allowed and v is not None and v is not False for k, v in vars(args).items())):
            raise rebase.RebaseError("sequential training cannot be combined with a project rebase or remote runner")
        manifest = train_sequential(args.sequential_domains, args.target, args.adapter_out, **sequential_options)
        print(json.dumps(manifest, indent=2))
        return 0
    if sequential_options or args.adapter_out:
        raise rebase.RebaseError("adapter training options require --sequential-domains")
    if args.resume:
        given = [flag for name, flag in START_ONLY if getattr(args, name) not in (None, False)]
        if given:
            raise rebase.RebaseError(f"{', '.join(given)} only apply when a rebase starts; `graft rebase "
                                     f"--continue` keeps what the run started with. `graft rebase --abort` and "
                                     f"start again to change {'it' if len(given) == 1 else 'them'}")
    project = config.load()
    if args.resume and args.guard:
        current = rebase.in_progress(project)
        recorded = certificate.rails_of(current)["guard"] if current else None
        if certificate.RANK.get(args.guard, 0) < certificate.RANK.get(recorded, 0):
            raise rebase.RebaseError(f"`graft rebase --continue` cannot lower the rails this run was checked "
                                     f"under (guard: the run has {recorded}, --guard {args.guard} would lower "
                                     f"it). Rails can be raised on --continue, not lowered: keep them, or "
                                     f"`graft rebase --abort` and start again with the lower rails")
    if args.cascade:
        if args.target and args.target != args.cascade[0]:
            raise rebase.RebaseError(f"--cascade {args.cascade[0]} {args.cascade[1]} rebases onto {args.cascade[0]}; "
                                     f"--target says {args.target}")
        args.target = args.cascade[0]
    if args.abort:
        state = rebase.abort(project)
        if not state:
            print("no rebase is in progress")
            return 1
        print(f"dropped the rebase onto {state['target']}; nothing it trained was deleted "
              f"({rebase.run_dir_of(project, state).relative_to(project.root)})")
        return 0
    if args.fetch is not None or args.cancel:
        from graft import remote
        try:
            if args.cancel:
                return remote.cancel(project)
            try:
                genome_id = _load(project).id
            except genome.GenomeError:
                genome_id = None
            return remote.fetch(project, args.fetch or None, genome_id, args.keep_remote)
        except remote.RemoteError as err:
            raise rebase.RebaseError(str(err)) from None
    found = _load(project)
    if args.runner == "modal":
        return _rebase_on_modal(args, project, found.id)
    if args.gpu:
        print("--gpu only applies with --runner modal", file=sys.stderr)
        return 2
    if args.resume:
        # rails given again are raised (never lowered: Rebase.resume refuses that, flag or graft.toml alike)
        overrides: dict[str, Any] = {name: True for name in ("allow_defer", "cap_lock", "preconditions",
                                                              "in_flight", "closure") if getattr(args, name)}
        if args.guard:
            overrides["guard"] = args.guard
        run = rebase.Rebase.resume(project, found, overrides, tick=_tick)
        if args.ladder:
            run.state["ladder"] = project.ladder(args.ladder.split(","))
        if args.rounds:
            run.state["options"]["rounds"] = run.options["rounds"] = args.rounds
        if args.enforce_all and not run.opt("enforce_all", False):
            run.state["options"]["enforce_all"] = run.options["enforce_all"] = True
            run.state["excluded"] = None   # the cases the source fails are checked again, and kept this time
    else:
        if not args.target:
            print("graft rebase needs --target <model> (or --cascade, --continue, or --abort)", file=sys.stderr)
            return 2
        options: dict[str, Any] = {"rounds": args.rounds} if args.rounds else {}
        if args.skip_raw:
            options["skip_raw"] = True
        if args.cascade:
            options["cascade"] = args.cascade[1]
        if args.in_flight:
            options["in_flight"] = True
        if args.closure:
            options["closure"] = True
        if args.enforce_all:
            options["enforce_all"] = True
        if args.allow_defer:
            options["allow_defer"] = True
        if args.guard:
            options["guard"] = args.guard
        if args.cap_lock:
            options["cap_lock"] = True
        if args.min_resolved is not None:
            options["min_resolved"] = args.min_resolved
        if args.preconditions:
            options["preconditions"] = True
        source = args.source or project.rebase.get("source")
        run = rebase.Rebase.start(project, found, args.target, source,
                                  project.ladder(args.ladder.split(",") if args.ladder else None), options,
                                  tick=_tick)
    run.state.setdefault("command_digests", []).append(args.command_digest)
    # An ordinary continuation can raise rails in graft.toml. Record each invocation separately.
    run.state.setdefault("config_digests", []).append(harness.config_digest(project))
    run.save()
    return run.run()


def _rebase_on_modal(args: argparse.Namespace, project: config.Project, genome_id: str) -> int:
    from graft import remote
    argv: list[str] = []
    if args.resume:
        current = rebase.in_progress(project)
        if not current:
            raise rebase.RebaseError("no rebase is in progress to continue")
        argv.append("--continue")
        models = [current["target"], *([current["source"]] if current.get("source") else [])]
    else:
        if not args.target:
            print("graft rebase needs --target <model> (or --continue, or --abort)", file=sys.stderr)
            return 2
        if rebase.in_progress(project):
            raise rebase.RebaseError("a rebase is already in progress: `graft rebase --continue` or `--abort`")
        source = args.source or project.rebase.get("source")
        argv += ["--target", args.target] + (["--source", args.source] if args.source else [])
        second = args.cascade[1] if args.cascade else project.raw.get("episodes", {}).get("cascade")
        models = [args.target, *([source] if source else []), *([second] if second else [])]
    for flag, value in (("--ladder", args.ladder), ("--rounds", args.rounds)):
        if value:
            argv += [flag, str(value)]
    if args.enforce_all:
        argv.append("--enforce-all")
    if args.skip_raw and not args.resume:
        argv.append("--skip-raw")
    if args.allow_defer:
        argv.append("--allow-defer")
    if args.guard:
        argv += ["--guard", args.guard]
    if args.preconditions:
        argv.append("--preconditions")
    if args.cap_lock:
        argv.append("--cap-lock")
    if args.in_flight:
        argv.append("--in-flight")
    if args.closure:
        argv.append("--closure")
    if args.cascade and not args.resume:
        argv += ["--cascade", *args.cascade]
    if args.min_resolved is not None:
        argv += ["--min-resolved", str(args.min_resolved)]
    try:
        return remote.run(project, argv, args.gpu, models, genome_id, args.keep_remote)
    except remote.RemoteError as err:
        raise rebase.RebaseError(str(err)) from None


def _log(args: argparse.Namespace) -> int:
    project = config.load()
    known = rebase.runs(project)
    if args.json:
        print(json.dumps([{k: s.get(k) for k in ("run", "target", "source", "status", "outcome", "genome",
                                                 "started", "finished")} for s in known], indent=2))
        return 0
    if not known:
        print("no rebase has run here yet")
        return 0
    width = max(len(f"{s['target']}/{s['run']}") for s in known)
    for state in reversed(known):
        kept = rebase.graft_stage(state)
        last = next((s for s in state["stages"] if s["stage"] == kept), {})
        score = f"{last.get('passed', 0)}/{last.get('total', 0)}" if last else ""
        print(f"{state['target'] + '/' + state['run']:<{width}}  {state['status']:<9} "
              f"{state.get('outcome') or '':<13}{score:<9}{state.get('started', '')}  "
              f"from {state.get('source') or 'references'}")
    return 0


def _own_certificate(path: Path) -> dict[str, Any]:
    try:
        cert = signing.load_json(path.read_bytes())
    except (OSError, ValueError) as err:
        raise signing.SigningError(f"could not read a certificate from {path}: {err}") from None
    if not certificate.well_formed(cert):
        raise signing.SigningError(f"{path} is not a well-formed graft certificate")
    return cert


def _show(args: argparse.Namespace) -> int:
    project = config.load()
    state = rebase.find_run(project, args.run, for_graft=args.graft)
    folder = rebase.run_dir_of(project, state)
    if args.graft:
        graft = state["graft"]
        if graft.get("kind") == "prompt":
            print(graft["system"])
        elif graft.get("kind") == "lora":
            print(rebase.adapter_path(project.root, graft))
        elif state.get("status") == "passed":
            print("no graft: the new model already passes as it is", file=sys.stderr)
        elif state.get("status") != "aborted":
            print(f"{state['target']}/{state['run']} is {state['status']}; it has no graft yet", file=sys.stderr)
        else:
            print(f"{state['target']}/{state['run']} is {state['status']}; it has no graft to apply", file=sys.stderr)
            return 1
        return 0
    path = folder / "certificate.json"
    if not path.is_file():
        print(f"{state['target']}/{state['run']} is {state['status']}; it has no certificate yet")
        return 1
    cert = _own_certificate(path)
    if args.json:
        print(json.dumps(cert, indent=2, ensure_ascii=False))
    else:
        print(certificate.report(cert), end="")
    if not certificate.intact(cert):
        print(f"\nWARNING: {path} was changed after graft wrote it: its digest no longer matches.", file=sys.stderr)
        return 1
    problem = rebase.adapter_problem(cert.get("graft") or {}, project.root)
    if problem:
        print(f"\nWARNING: {problem}. This certificate does not describe what is on disk now.", file=sys.stderr)
        return 1
    sig = signing.load_signature(path.with_name(signing.NAME))
    if sig is not None and not args.json:
        mark = "" if sig.get("certificate_digest") == cert.get("digest") else " (for another certificate: sign again)"
        print(f"\nSigned by {signing.signer(sig)}{mark}. Check it with "
              f"`graft check-certificate {folder} --key <public key>`.")
    return 0


def _export(args: argparse.Namespace) -> int:
    try:
        certified = export.bundle(config.load(), args.run, args.out, args.format, args.base_model, args.quant,
                                  args.llama_cpp, args.envelope)
        if args.base_model and certified and args.base_model not in certified:
            print(f"note: the certificate was checked on {' / '.join(certified)}, not on {args.base_model!r}; "
                  f"it holds only if they are the same weights", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as err:
        raise rebase.RebaseError(f"could not export: {err}") from err
    print(args.out)
    return 0


def _models(args: argparse.Namespace) -> int:
    project = config.load()
    rows = []
    for name, spec in project.models.items():
        row: dict[str, Any] = {"model": name, "ok": False}
        try:
            runner = runners.build(name, spec, project.root)
            row["runner"] = runner.fingerprint().get("runner")
            row["where"] = (runners.public_url(str(spec["endpoint"])) if spec.get("endpoint")
                            else spec.get("path") or " ".join(map(str, spec.get("argv", []))))
            if isinstance(runner, runners.OpenAI):
                runner.retries = 0          # a quick look, not an overnight run
                reply = runner.complete([{"role": "user", "content": "Reply with the word ok."}])
                row["ok"], row["note"] = True, f"answers ({len(reply['content'])} characters)"
            else:
                row["ok"], row["note"] = True, "not contacted: it loads when first used"
        except runners.RunnerError as err:
            row["note"] = str(err)
        rows.append(row)
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print(f"no models in {config.FILE} yet; add a [models.<name>] table")
    else:
        width = max(len(r["model"]) for r in rows)
        for row in rows:
            print(f"{row['model']:<{width}}  {'ok   ' if row['ok'] else 'ERROR'}  {row.get('where', '')}  "
                  f"{row.get('note', '')}")
    return 0 if all(r["ok"] for r in rows) else 1


def _keygen(args: argparse.Namespace) -> int:
    path = (args.key or signing.default_key()).expanduser()
    public = signing.keygen(path)
    print(f"private key  {path}   (keep it secret; graft never copies it)")
    print(f"public key   {path.with_suffix('.pub')}")
    print(signing.public_line(public))
    return 0


def _sign(args: argparse.Namespace) -> int:
    project = config.load()
    state = rebase.find_run(project, args.run)
    folder = rebase.run_dir_of(project, state)
    path = folder / "certificate.json"
    if not path.is_file():
        raise signing.SigningError(f"{state['target']}/{state['run']} is {state['status']}; it has no certificate")
    cert = _own_certificate(path)
    sig = signing.sign(cert, (args.key or signing.default_key()).expanduser())
    (folder / signing.NAME).write_text(json.dumps(sig, indent=2) + "\n", encoding="utf-8")
    verdict = "passed" if cert.get("passed") else "did NOT pass"
    print(f"signed {state['target']}/{state['run']} ({verdict}) with {sig['key_id']}")
    print(folder / signing.NAME)
    return 0


def _check_certificate(args: argparse.Namespace) -> int:
    payload: list[str] = []
    notes: list[str] = []
    try:
        if args.path.suffix == ".zip":
            # a bundle: its certificate, and whether what it ships is what that certificate describes
            bundle = signing.read_bundle(args.path)
            cert, sig, payload, notes = bundle.cert, bundle.sig, bundle.problems, bundle.notes
        else:
            path = args.path / "certificate.json" if args.path.is_dir() else args.path
            cert = signing.load_json(path.read_bytes())
            sig = signing.load_signature(path.with_name(signing.NAME))
    except (OSError, KeyError, ValueError) as err:
        raise signing.SigningError(f"could not read a certificate from {args.path}: {err}") from None
    if not certificate.well_formed(cert):
        raise signing.SigningError(f"{args.path} is not a well-formed graft certificate")
    if args.path.is_dir():
        payload, notes = signing.folder_check(args.path, cert)
    elif args.path.suffix != ".zip" and (args.path.parent / "graft.json").is_file():
        notes = [f"the graft.json beside it was not checked: name the folder {args.path.parent} to check both"]
    trusted = [signing.read_public(k) for k in args.key]
    found = signing.problems(cert, sig, trusted) + payload
    if args.require_signature and not trusted:
        found.append("--require-signature needs --key with a public key you trust")
    if args.harness_sha256 is not None and not harness.matches(cert.get("harness"), args.harness_sha256):
        found.append("missing or different evaluation harness (expected --harness-sha256)")
    if not cert.get("passed") and not args.allow_conflict:
        found.append(f"the rebase did not pass (outcome: {cert.get('outcome')})")
    totals = cert["totals"]
    print(f"certificate  {cert['source'].get('name')} onto {cert['target'].get('name')}, "
          f"run {cert.get('run')}, {totals.get('passed')}/{totals.get('total')} cases, "
          f"genome {str(cert['genome'].get('id'))[:12]}")
    if trusted and sig and not found:
        print(f"signed by    {signing.signer(sig)} (trusted)")
    elif not trusted:
        print("signature    not checked: pass --key with a public key you trust" if sig is not None
              else "signature    none")
    for note in notes:
        print(f"note         {note}")
    for problem in found:
        print(f"FAIL         {problem}")
    if found:
        print("REJECTED")
    elif trusted:
        print("OK")
    else:
        # without a trusted key the digest is only a checksum: anyone who edits the certificate can recompute it
        print("OK (digest only: the certificate is consistent with itself, but anyone who edits it can recompute "
              "its digest. Pass --key to check that a key you trust signed it)")
    return 0 if not found else 1


def _samples(args: argparse.Namespace) -> int:
    from graft.samples import unpack

    try:
        count = unpack(args.destination)
    except (OSError, ValueError) as err:
        print(f"cannot copy examples: {err}", file=sys.stderr)
        return 1
    print(f"Copied {count} files to {args.destination}")
    return 0


def _studio(args: argparse.Namespace) -> int:
    from importlib.util import find_spec

    from graft.studio import serve

    if not find_spec("cryptography"):
        print("Studio needs the studio extra: " + install_hint("studio"), file=sys.stderr)
        return 2
    if args.view == "observatory":
        return serve()
    return serve("/studio" if args.view == "refunds" else "/" + args.view)


COMMANDS = {**dict.fromkeys(enterprise.COMMANDS, enterprise.command),
            **dict.fromkeys(("wrap", "replay", "proxy", "mcp-guard", "verify-receipt", "verify-chain"), proxy.command),
            "audit-policy": audit.command, "harden": hardening.command, "studio": _studio,
            "simulate": simulation.command,
            "check-rails": rails.command, "samples": _samples,
            "init": _init, "status": _status, "rule": _rule, "capture": _capture, "import": _import,
            "scrub": _scrub, "report": _report, "check": _check,
            "verify": _verify, "rebase": _rebase, "log": _log, "show": _show, "models": _models, "export": _export,
            "keygen": _keygen, "sign": _sign, "check-certificate": _check_certificate}


def _bare_guard(argv: list[str]) -> tuple[list[str], str | None]:
    """`graft verify --guard MODEL` worked in 0.5, when --guard took no value. Now that it takes an optional mode,
    argparse would read the model name as the mode: a bare --guard followed by anything that is not a mode is
    --guard tools, and that word is left for the positional model."""
    command = next((a for a in argv if not a.startswith("-")), None)
    if command != "verify":
        return argv, None
    for index, arg in enumerate(argv[:-1]):
        if arg == "--":
            break
        following = argv[index + 1]
        if arg == "--guard" and not following.startswith("-") and following not in episodes.GUARD_MODES:
            return [*argv[:index], "--guard=tools", *argv[index + 1:]], following
    return argv, None


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    argv, after_guard = _bare_guard(list(sys.argv[1:] if argv is None else argv))
    args, extra = parser.parse_known_args(argv)
    if extra:
        if after_guard is not None and extra == [after_guard]:     # `verify small --guard loose`: a bad mode
            parser.error(f"argument --guard: invalid choice: {after_guard!r} "
                         f"(choose from {', '.join(map(repr, episodes.GUARD_MODES))})")
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    if not args.command:
        parser.print_help()
        return 0
    if args.command == "rebase":
        args.command_digest = genome.digest(["graft", *argv])
    try:
        if args.command == "audit-policy":
            if args.policy:
                if args.domain != "." or args.sandbox or args.count != 10000:
                    parser.error("use --policy separately from domain sandbox options")
                return enterprise.command(args)
            if args.reference or args.review_sample or args.summary or args.solver != "integer":
                parser.error("--reference, --review-sample, --summary and --solver z3 require --policy")
        return COMMANDS[args.command](args)
    except ERRORS as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; a rebase in progress keeps its state (`graft rebase --continue`)", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0
