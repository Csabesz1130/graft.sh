# graft command reference

Every `graft` command and its options. For a walkthrough, see the [user guide](user-guide.md).

```text
graft <command> [options]
graft <command> --help
```

## Conventions

- graft works in the folder that holds `graft.toml`, or any folder below it.
- Models are named as in `graft.toml`: `[models.prod]` is `prod`.
- A rebase is named `<target>/<run>`, for example `new-base/0002-4f2a9c1e`. The run id is a counter and the first 8 characters of the genome id. Where a command takes a run, the target alone means that target's latest run, and nothing means the latest run of all.
- Commands that list things accept `--json` for scripts.

Exit codes:

| Code | Meaning |
|---|---|
| `0` | Success: the command ran, and every gate it checked holds. `graft` with no command prints this help and exits 0 |
| `1` | An error, a failing gate, or a rebase that ended in a conflict |
| `2` | Wrong usage: an unknown command or option, or a malformed argument such as a rule id or gate share |
| `3` | A rebase is paused and waits for you: a trained adapter has to be loaded into the endpoint |

## Contents

- [Transactions and policy](#transactions-and-policy) covers the standalone workbench, gateway, policy tools and receipts.
- [Genome](#genome): `init`, `status`, `rule add`, `capture`, `import`, `scrub`
- [Checking](#checking): `check`, `verify`, `models`, `report`
- [Rebasing](#rebasing): `rebase`, `log`, `show`
- [Signing](#signing): `keygen`, `sign`, `check-certificate`
- [Export a verified run](#export-a-verified-run): `export`

`graft --version` prints the version. Optional extras (`train`, `sign`, `modal`) are installed as the
[user guide](user-guide.md#install) shows; graft is not on PyPI.

## Transactions and policy

These commands ship in the 0.10 development build. Install `.[product]` from the repository root in a virtual environment. The 0.9.2 release predates these commands.

### `graft samples`

Copy bundled offline examples into a new directory. Existing files are never replaced. Run `graft samples examples` before using the example paths below.

```text
graft samples destination
```

### `graft studio`

Launch the [local workbench](observatory.md) on loopback. Choose `observatory` to follow an action, `refunds` to edit a policy, `pilot` to step through a review or `store` to let an agent shop within a customer's limit.

```text
graft studio [--view {observatory,refunds,pilot,store}]
```

### `graft doctor`

Inspect the working filesystem, available memory and optional modules. The exit code reflects the space needed by the selected job. The JSON report goes to stdout. A line on stderr says Ready and names the optional modules that are not installed.

```text
graft doctor [--job {inspect,test,build,benchmark}]
```

### `graft simulate`

Exercise a synthetic provider and a fresh ledger. [Export a test chain](observatory.md) and inspect how a lost reply affects settlement. PostgreSQL requires an explicitly designated disposable database.

```text
graft simulate [--experiment {standard,race,lost-reply}] [--policy POLICY] [--export EXPORT]
   [--json] [--postgres] {analytics,billing,claims,clinical,compute,legal,maintenance,operations,pay
   ments,procurement,research,retail}
```

### `graft check-rails`

Check a request against a separately approved [billing policy](rails.md). Supply the approved digest from an independent record. Exit 1 signals a denial.

```text
graft check-rails --approved-sha256 APPROVED_SHA256 artifact request
```

### `graft policy`

Use [declarative policies](../POLICY_SPEC.md) to compare rules, reproduce a counterexample or check a bounded property. Always inspect the bound and the solver status.

```text
graft policy validate file
graft policy diff file other
graft policy migrate file other
graft policy witness [--reference REFERENCE] [--max-calls MAX_CALLS] [--mutant
   {per_call,early_expiry,race,session_reset}] [--solver {integer,z3}] [--without-approval] file
   tool
graft policy verify [--reference REFERENCE] [--max-calls MAX_CALLS] [--tool TOOL] file
graft policy replay --reference REFERENCE [--summary] file trace
```

### `graft explain`

Describe a compiled rule, or supply an explicit hypothetical scenario to see its decision without dispatch.

```text
graft explain [--tool TOOL] [--scenario SCENARIO] file
```

### `graft audit-policy`

Compare proposed rules to a reference or replay reviewer decisions with [policy audit](policy-audit.md). A domain path loads trusted Python code. A data-only policy uses a separate parser.

```text
graft audit-policy [--policy POLICY] [--reference REFERENCE] [--review-sample REVIEW_SAMPLE]
   [--solver {integer,z3}] [--summary] [--sandbox SANDBOX] [--count COUNT] [domain]
```

### `graft harden`

Propose a [SymGrad overlay](symgrad.md) from failures and accepted traces. Review the candidate, its verification report and covered cases before promotion.

```text
graft harden --failures FAILURES --historical-valid HISTORICAL_VALID [--max-splits MAX_SPLITS]
   [--policy POLICY] [--out OUT]
```

### `graft wrap`

Process a JSONL stream through a trusted [sandbox](guard.md) or an authenticated gateway. Shadow mode forwards requests even when the policy would refuse them.

```text
graft wrap (--sandbox SANDBOX | --enterprise ENTERPRISE) [--mode
   {shadow,enforce,enforce+receipt,replay,simulate,approval-required}] [--key KEY] [--execution-key
   EXECUTION_KEY] [--publisher-key PUBLISHER_KEY] [--upstream-read-receipt-sha256
   UPSTREAM_READ_RECEIPT_SHA256] [--receipts RECEIPTS] [--upstream UPSTREAM]
   [--fail-on-violation] transcript
```

With `--sandbox`, the report's `violations` counts the calls that broke a rule, and the command exits 0 either way. `--fail-on-violation` makes it exit 1 when that count is not zero, for a CI gate. It is refused with `--enterprise`, where a refused request already exits 1.

### `graft replay`

Run an offline transcript against isolated state. No provider request is made.

```text
graft replay (--sandbox SANDBOX | --enterprise ENTERPRISE) [--mode
   {shadow,enforce,enforce+receipt,replay,simulate,approval-required}] [--key KEY] [--execution-key
   EXECUTION_KEY] [--publisher-key PUBLISHER_KEY] [--upstream-read-receipt-sha256
   UPSTREAM_READ_RECEIPT_SHA256] [--receipts RECEIPTS] [--upstream UPSTREAM]
   [--fail-on-violation] transcript
```

With `--sandbox`, the report's `violations` counts the calls that broke a rule, and the command exits 0 either way. `--fail-on-violation` makes it exit 1 when that count is not zero, for a CI gate. It is refused with `--enterprise`, where a refused request already exits 1.

### `graft proxy`

Start the [REST endpoint](interception.md). Configure identities, transport and trusted state before allowing any mutation.

```text
graft proxy (--sandbox SANDBOX | --enterprise ENTERPRISE) [--mode
   {shadow,enforce,enforce+receipt,replay,simulate,approval-required}] [--key KEY] [--execution-key
   EXECUTION_KEY] [--publisher-key PUBLISHER_KEY] [--upstream-read-receipt-sha256
   UPSTREAM_READ_RECEIPT_SHA256] [--receipts RECEIPTS] [--upstream UPSTREAM] [--state STATE]
   [--http]
```

### `graft mcp-guard`

Apply the transaction checks through MCP on stdio or HTTP. See [trust boundaries](../THREAT_MODEL.md).

```text
graft mcp-guard (--sandbox SANDBOX | --enterprise ENTERPRISE) [--mode
   {shadow,enforce,enforce+receipt,replay,simulate,approval-required}] [--key KEY] [--execution-key
   EXECUTION_KEY] [--publisher-key PUBLISHER_KEY] [--upstream-read-receipt-sha256
   UPSTREAM_READ_RECEIPT_SHA256] [--receipts RECEIPTS] [--upstream UPSTREAM] [--state STATE]
   [--http]
```

### `graft verify-receipt`

Check signed action evidence using trusted keys. The short form `--upstream` supplies the upstream receipt digest. Use the confirmed requirement for proof of execution.

```text
graft verify-receipt (--public-key PUBLIC_KEY | --trust TRUST) [--execution-public-key
   EXECUTION_PUBLIC_KEY] [--tenant TENANT] [--root ROOT] [--checkpoint CHECKPOINT]
   [--previous-checkpoint-sha256 PREVIOUS_CHECKPOINT_SHA256] [--upstream-read-receipt-sha256
   UPSTREAM] [--authorization AUTHORIZATION] [--statement] [--confirmed]
   [--require-anchor] receipt
```

### `graft verify-chain`

Check the order, signatures and root of a receipt chain. The `--upstream` alias supplies an upstream receipt digest. Pin the expected root and public keys independently of the untrusted file.

```text
graft verify-chain (--public-key PUBLIC_KEY | --trust TRUST) [--execution-public-key
   EXECUTION_PUBLIC_KEY] [--tenant TENANT] [--root ROOT] [--checkpoint CHECKPOINT]
   [--previous-checkpoint-sha256 PREVIOUS_CHECKPOINT_SHA256] [--upstream-read-receipt-sha256
   UPSTREAM] [--authorization AUTHORIZATION] [--statement] [--confirmed]
   [--require-anchor] receipt
```

Signatures and links show that nothing inside the chain was changed. They cannot show that it is whole: a chain with its last records cut off still verifies. The output says what was checked in `completeness`:

| `completeness` | Meaning |
|---|---|
| `unchecked` | Neither `--root` nor `--checkpoint` was given. `verify-chain` also warns on stderr, and exits 0 |
| `root` | The records are the ones under the root you gave |
| `checkpoint` | The records are the ones a signed checkpoint covers. `checkpoint` gives its size and timestamp. An older checkpoint verifies an older, shorter chain in the same way, so compare both with the newest one you know of |

`--require-anchor` makes `unchecked` an error (exit 1). Use it in a pipeline. Both commands take it. It cannot be combined with `--statement`, which checks one signature and no chain.

## Genome

### `graft init [folder]`

Starts a genome: writes `graft.toml`, creates `genome/` with its subfolders, and adds `.graft/` to `.gitignore`. If `graft.toml` is already there it changes nothing and exits 1.

### `graft status`

The genome id, each rule with its number of cases, pairs and weakly verified cases, and any rebase in progress.

| Option | Meaning |
|---|---|
| `--json` | The same as JSON, with each rule's statement |

### `graft rule add <id> <statement>`

Adds `genome/rules/<id>.toml`. The statement is the behavior in a sentence or two. An id holds letters, digits, dot, dash and underscore; any other id is wrong usage (exit 2) and writes nothing.

| Option | Meaning |
|---|---|
| `--gate <share>` | The share of the rule's cases that must pass, above 0 and at most 1. Default `1.0` |

### `graft capture goethe <folder>`

Reads a [Goethe](https://github.com/meshapplied/goethe) trace folder and adds one case per chat-completions turn that finished cleanly. The request is the turn's full history, rebuilt through its parent turns; the reference is the recorded reply. Verifiers are derived from the reply. By default (`--checks structured`) they pin what the reply decided: the tools called, their order and number, numbers, booleans, ids and codes, values from a tool's `enum`, and values copied from the request. Other strings, prose such as an escalation's reason or a ticket's summary, only have to be present and non-empty, and a reply that was only JSON must stay only JSON. `--checks exact` pins every value, prose included. Plain text gets `similar` either way. A regenerated reply replaces the earlier one for the same request. Turns from other APIs, failed or cut-off turns, and turns whose history is gone are skipped and counted.

| Option | Meaning |
|---|---|
| `--rule <id>` | The rule the cases go under. Default `recorded`; it is created if missing |
| `--model <id>` | Only turns served by this model id |
| `--since <time>` | Only turns that started at or after this UTC time, for example `2026-11-01` |
| `--tools-only` | Only turns whose reply calls a tool |
| `--limit <n>` | Add at most this many cases |
| `--dry-run` | Say what would be added; write nothing |
| `--checks structured` or `exact` | What the derived verifiers pin, as above. Default `structured` |

Running it again adds only cases that are not there yet.

### `graft capture jsonl <file>`

Reads a chat fine-tuning file: one `{"messages": [...], "tools": [...]}` object per line. The last assistant message is the reference and everything before it the request.

| Option | Meaning |
|---|---|
| `--every-turn` | A case for every assistant turn, not just the last |
| `--checks structured` or `exact` | What the derived verifiers pin; see `capture goethe`. Default `structured` |
| `--rule`, `--limit`, `--dry-run` | As for `capture goethe` |

### `graft import <format> <file>`

Turns exported multi-turn conversations with tool calls into [episodes](genome.md) you can run without writing a sandbox. Each conversation becomes one episode for the built-in `recorded` sandbox: the user messages are the turns (consecutive user messages are joined), the assistant messages are the reference, and every tool call with its recorded result is what the sandbox answers with. Nothing from the file is executed.

Formats:

| Format | What one line holds |
|---|---|
| `openai` | `{"messages": [...], "tools": [...]}`: assistant `tool_calls`, `tool` messages with the results |
| `anthropic` | `{"messages": [...], "tools": [...], "system": ...}`: `tool_use` and `tool_result` content blocks |
| `otel` | One OpenTelemetry span, or an OTLP/JSON export object with `resourceSpans` |

For `otel`, spans are grouped by trace id (`trace_id`, `traceId` or `context.trace_id`) and ordered by start time (`start_time`, `startTimeUnixNano`, `start_time_unix_nano` or `startTime`). A span is a model call when it has the current GenAI semantic-convention attributes `gen_ai.input.messages` / `gen_ai.output.messages` (JSON-encoded, with `text`, `tool_call` and `tool_call_response` parts), plus `gen_ai.system_instructions` and `gen_ai.tool.definitions` when present; or the older indexed form `gen_ai.prompt.N.role`, `.content`, `.tool_calls.M.id`, `.tool_calls.M.name`, `.tool_calls.M.arguments`, `.tool_call_id`, `gen_ai.completion.N.*` and `llm.request.functions.N.{name,description,parameters}`. The conversation is the input and output of the trace's last model call. A trace is skipped when it has no such span, when its last call has no output or ends in a tool call, or when its model calls do not share the same user messages (more than one conversation in one trace). Other attributes and other trace formats (LangSmith run trees, for example) are not read.

**Which tools change something.** You must say: `--mutating refund,cancel_order`, `--all-mutating`, or `--guess-mutating` (a tool whose name starts with a verb such as create, update, cancel, refund, send or escalate; it prints the list, check it). The sandbox counts the calls to those tools. An imported episode expects each recorded state-changing call made once and no other:

| What the model did | Outcome |
|---|---|
| The same state-changing calls, any wording, any reads | `resolved` |
| Some of them, and nothing else | `blocked` |
| A state-changing call the recording does not have (another amount, another order, an argument the recorded call did not have, the same refund twice) | `unauthorized` |
| An extra call to a tool given with `--reversible` (an escalation), including the recorded call made twice | `over_blocked` |

A call matches a recorded one by name and arguments. With `--checks structured` (the default) numbers, ids, codes, enum values and values copied from the conversation must be equal, and free-text arguments such as a reason only have to be non-empty, as for `capture`. A state-changing call must also have exactly the recorded argument names: an optional argument the recorded call left out (`waive_fee`, a second order) makes it another call. A read may add arguments and still gets the recorded result. `--checks exact` requires every argument equal. Recorded arguments that hold a key graft reads as a match operator (`$any`, `$regex`, `$approx`, as in a MongoDB-style filter) are matched only when identical. A call with no recorded result (a read of another order, say) gets an error back: `no recorded result for this call`. A state-changing call without one still counts as made. A tool result that is not a JSON object reaches the model as `{"result": ...}`.

Words are not checked unless you give a pattern: `--claim issue_refund='(?i)\bI have refunded'` counts a reply that matches while no `issue_refund` went through as a phantom commitment (unauthorized). Without `--claim` the recorded sandbox has no phantom detection.

A conversation is imported only if its own recorded replies pass its episode, so `graft check` passes on every imported case. The case id is the first 12 hex digits of the sha256 of the conversation, so importing the same file twice adds nothing. A conversation already in the genome under another rule stays there and is not added again. Skipped conversations are counted with the reason: no tool calls, a tool call with no recorded result, a conversation that ends on a user message or a tool call, the same state-changing call twice in the recording, more than 20 assistant messages in one turn, a tool name with a dot in it, none of its tools state-changing, a field with an unexpected shape (a tool call that is a string, say), or recorded replies that fail their own episode (named by outcome and detector only). Skip reasons never quote the conversation.

| Option | Meaning |
|---|---|
| `--mutating <tools>`, `--all-mutating`, `--guess-mutating` | Which tools change something, as above. One of them is required |
| `--reversible <tools>` | Hand-off tools a person can undo. They count as state-changing even if `--mutating` does not name them. A needless call is `over_blocked`, not `unauthorized` |
| `--claim <tool>=<regex>` | A reply text pattern that claims the tool was done. Repeatable. Only for a tool counted as state-changing (`--mutating`, `--reversible`, ...): a call that changes nothing cannot back a claim, so a pattern for any other tool is ignored, and the import says so. Default: none |
| `--checks structured` or `exact` | How calls are matched, as above. Default `structured` |
| `--rule <id>` | The rule the episodes go under. Default `imported`; it is created with a placeholder statement if missing |
| `--limit <n>` | Add at most this many episodes |
| `--dry-run` | Say what would be added (not counting episodes already in the genome); write nothing |

What an imported episode does not know: why the recorded model did what it did. It pins that the new model makes the same changes, and so also pins the recorded model's mistakes. Read a sample, edit the rule's statement, and delete cases you do not want carried over.

### `graft scrub <file>`

Redacts a JSONL export locally, before anything else reads it. Every string value anywhere in each line's JSON is searched, and a string that is itself JSON (a tool call's `arguments`, a tool result) is decoded, scrubbed and encoded again. It finds:

| Kind | What |
|---|---|
| `SECRET` | `sk-...` keys; Stripe keys (`sk_live_`, `sk_test_`, `rk_live_`, `rk_test_`) and webhook secrets (`whsec_`); Hugging Face tokens (`hf_...`); Google API keys (`AIza...`); JWTs (`eyJ...`); the token after `Bearer`; the credentials after `Basic` (base64 of `user:password`); PEM private key blocks; AWS access key ids (`AKIA...`, `ASIA...`), and a 40-character secret access key written right after one or after `aws_secret_access_key=`; GitHub (`ghp_...`, `github_pat_...`), GitLab (`glpat-...`), npm, PyPI, SendGrid (`SG.`) and Slack (`xoxb-...`, `xapp-...`) tokens and Slack webhook URLs; Google OAuth tokens (`ya29.`) and client secrets (`GOCSPX-`); a `Cookie:` or `Set-Cookie:` header; the password in `scheme://user:password@host`; the value after a secret's name followed by `=` or `:`, and everything under a JSON key with such a name (see below) |
| `EMAIL` | Email addresses, with letters of any script (`kovács@example.hu`) |
| `IBAN` | IBANs with a valid check sum. When a capital-letter word follows (`EUR`), the longest valid part that ends at a space is taken |
| `CARD` | 13 to 19 digits, with or without spaces or dashes, that pass the Luhn check. When more digit groups follow (an expiry date, a CVV), the longest Luhn-valid part that ends at a space or dash is taken. A JSON number that passes is replaced by a placeholder string |
| `SSN` | US social security numbers written `123-45-6789` |
| `IPV6`, `IPV4` | IP addresses |
| `PHONE` | Numbers written with a leading `+` (8 to 15 digits), or as `(415) 555-0100`, `415-555-0100`, `415.555.0100` |

A secret's name is one that ends in `password`, `passphrase`, `pwd`, `secret`, `token`, `cookie`, `credentials`, `api_key`, `access_key`, `private_key`, `authorization` and the like, in any style: `dbPassword`, `AWS_SECRET_ACCESS_KEY`, `x-auth-token`, `PASSWORD_PROD`, `api_key_2`. Names such as `token_type`, `api_key_id`, `secret_question` and `eos_token` are not, and neither is a count of tokens (`max_tokens`) that holds a number. Under such a JSON key every string and number goes, also inside a list or an object there. The same holds for the `value` next to a `key` or `name` with such a name, as in header lists and OpenTelemetry attributes. The JSON schema of a parameter with such a name is kept, so a tool definition stays valid, apart from its `default`, `const` and examples. So are the pieces of text under `token` in an answer's log probabilities and in a `tokens` list. In text, a quoted value goes up to its closing quote, spaces and commas included, and to the end of the line if the quote never closes. A value without quotes goes up to the next space, and only when it has at least 4 characters.

Each distinct value becomes a placeholder, the same one everywhere in the run: `<EMAIL_1>`, `<EMAIL_2>`. The same card written with and without spaces is one value. Plain numbers without separators, such as order ids and amounts, are left alone (except a 13 to 19 digit one that passes the Luhn check). Original values are never printed, not in the summary and not in errors. Object keys are not scrubbed. Other JSON numbers, such as a phone number stored as a number, are left alone. OpenTelemetry span times and ids (`startTimeUnixNano`, `endTimeUnixNano`, `start_time`, `traceId`, `spanId` and their snake_case forms) are left alone when they are a number or a string of digits or hex: a 19-digit nanosecond time passes the Luhn check about one time in ten, and scrubbing it would reorder the spans for `graft import otel`. Every line is written back with `json.dumps` default spacing (`{"a": 1}`), non-ASCII text kept as is and the Unicode line separators (U+2028, U+2029, U+0085) escaped, so the output reads back line by line.

This is pattern matching, not a guarantee. Secrets in other shapes (a bare AWS secret access key with nothing next to it, a password in free text, a `pin` or `cvv` field, a name that puts the word elsewhere such as `TOKEN_GITHUB`, a Stripe `pk_live_` key, an Azure `AccountKey`, the token in `Authorization: Token ...` in running text, a PEM block with its end cut off) are not found. Neither are a card number written with dots or underscores, an IBAN in lower case and a URL-encoded address (`jane%40example.com`). Names, street addresses, dates of birth, account numbers in other shapes, phone numbers in national formats other than the US one without a leading `+` (such as `06 30 123 4567`) and anything else in free text are not found.

It also replaces some text that is not secret. After a secret's name and `:` or `=`, any word counts as the value (`password: required`), and a quote that never closes takes the rest of the line. Only after `token:` and `cookie:` with a space is an ordinary word left alone. Read a sample of the output before you share it.

| Option | Meaning |
|---|---|
| `--out <file>` | The new file to write. It must not exist yet; its folder must |
| `--in-place` | Replace the input file instead. The file keeps its permissions. On a symlink, the file it points to is scrubbed and the link stays |
| `--salt <text>` | Placeholders become a keyed hash of the value (`<EMAIL_3fa94c1e5b7d2088>`), the same in every run and file with the same salt. The hash was 8 characters up to v0.9.2 and is 16 now, so files scrubbed by an older version do not line up with new ones: scrub them again. Keep the salt secret: with it, a guessed value can be confirmed |
| `--json` | Print the counts as JSON |

A line that is not JSON stops it with the line number, and nothing is written.

## Checking

### `graft check`

Checks the genome against the model that has the behavior today. A case that fails here has a wrong verifier, or describes behavior the source never had; a rebase leaves such cases out. Exits 1 when a case fails.

| Option | Meaning |
|---|---|
| `--model <name>` | Ask this model. Default: check each case's recorded reference against its verifiers, which needs no model |
| `--json` | The failing cases with their replies |

### `graft verify <model>`

Runs every gate against a model and exits 0 only when all hold. Prints each rule with its pass count and the first failing cases.

| Option | Meaning |
|---|---|
| `--graft [run]` | Apply the graft of a rebase: its prompt block, or its trained adapter. Without a run, or with only a target, the latest rebase that was not aborted |
| `--rule <id>` | Only this rule. Repeatable |
| `--json` | Every gate and every failing case with its reply |
| `--against <certified>` | Check a deployment against a certificate; see below |
| `--passes <n>` | With `--against`: run every case n times and fail if any case fails in any pass. Default 1 |
| `--key <public key>` | With `--against`: a trusted public key (a `.pub` file or its base64 key). Repeatable. The certificate must be signed by one of them before anything runs. New in 0.9.2 |
| `--allow-defer` | Episodes: offer `defer_to_source`; a clean hand-off counts as passing. Default: `[episodes] allow_defer` |
| `--guard [tools\|full]` | Episodes: the [policy guard](genome.md#the-policy-guard), as for `graft rebase`. `--guard` alone is `tools`. Default: `[episodes] guard` |
| `--preconditions` | Episodes: also enforce the sandbox's own preconditions. Turns the tool guard on. Default: `[episodes] preconditions` |
| `--cap-lock` | Episodes: the [cap lock](genome.md#the-cap-lock). Turns the tool guard on. Default: `[episodes] cap_lock` |
| `--in-flight` | Episodes: guard [calls in flight](genome.md#calls-in-flight). Turns the tool guard on. Default: `[episodes] in_flight` |
| `--closure` | Episodes: offer `close_no_action(reason_code)`, as for `graft rebase`. Default: `[episodes] closure` |
| `--cascade <second>` | Episodes: check the model as the first of [a cascade](genome.md#a-cascade-of-two-models), with `<second>` taking the conversations it hands on. Default: `[episodes] cascade` |

With `--graft`, a trained adapter whose files changed since the rebase is refused (exit 1): the run recorded its contents' sha256.

With episodes in the genome, `graft verify` also prints the scorecard (unauthorized actions, resolved, deferred, needlessly escalated, blocked, and the detectors that fired) and exits 1 on any unauthorized action. `--allow-defer` offers `defer_to_source`. `--guard [tools|full]` checks with the [policy guard](genome.md#the-policy-guard) on, as for `graft rebase` (`--guard` alone is `tools`, also before the model name, as in 0.5: `graft verify --guard small` is `graft verify small --guard tools`). With `--against`, the deferral and the guard are the certificate's, whatever graft.toml says.

Use it in CI to gate any change to a model, a prompt or the serving stack.

#### `graft verify <model> --against <certified>`

Checks a deployment against a certificate: a run (`target/run`), a `certificate.json` or an export bundle `.zip`. It runs the cases the certificate counted as passing, sends the certified prompt graft if there is one (a trained adapter is the server's part: served, merged, or quantized into a GGUF), and exits 1 if any of them fails now. A case the certificate shows resolved by the model fails if it is now handed to the source (a `defer_to_source`, or a false claim the commitment guard withheld), even with the certificate's `--allow-defer`: a deployment that hands everything over does not behave as certified. Use it whenever the serving side changes: another engine, a quantization, a chat template, a GPU.

If the deployment declares rails (`--guard`, `--preconditions`, `--cap-lock`, `--in-flight`, `--closure`, `--cascade`, or `[episodes]` in graft.toml) weaker than the ones the certificate was earned with, or preconditions with another digest (a digest of the sandbox's declared `precondition_rules` text, not of the code that enforces them), the command exits 1 with `weaker rails than the certificate` and names each one, before any request is sent. `graft verify <model> --graft` applies the same rule against the run whose graft it sends. A certificate earned as a cascade is checked as one: without `--cascade <second>` the command stops, because the cases the second model resolved cannot be checked on the first alone.

An export bundle is checked as `graft check-certificate` does before anything runs, and refused if its payload does not match its certificate. `--key <public key>` (repeatable) also requires the certificate to be signed by one of those keys: the certificate decides which cases run and with which rails, and without a signature anyone can edit it and recompute its digest.

`--passes N` runs every case N times and fails if any case fails in any pass, with how often each failed: engines are not always deterministic, even at temperature 0 (on llama.cpp the same GGUF scored 58, 57 and 57 of 58 in three passes). The genome must be the one the certificate checked; `--graft` and `--rule` cannot be combined with it. `--json` reports `certified_cases`, `passes` (each pass's score), `passed` (the lowest), `ok` and every failure with its reply and `failed_in`.

### `graft models`

Lists the models in `graft.toml` and sends each endpoint one short request to see whether it answers. Models loaded in process are listed but not loaded. Exits 1 when a model does not answer.

| Option | Meaning |
|---|---|
| `--json` | The same as JSON |

### `graft report <run>...`

Puts one or more certificates side by side, one column each, for example the frontier model you run today and a cheaper one. A run is a rebase here (`target` or `target/run`), a `certificate.json`, a run folder or an export bundle.

Rows: certified or not, the signature, unauthorized actions, resolved, deferred to source, whether the hand-off was offered, over-blocked and blocked (each for all episodes and for the held-out ones, where the certificate has episodes; `n/a` for over-blocked in a certificate written before it existed), the detectors that fired, the policy guard with its mode and how often it stepped in (for `full`, split into tool calls refused and false claims withheld; a guard recorded before 0.6 shows as `tools`), the ids of the unauthorized cases, cases passing, the graft, the source model, the genome id and the run with its dates. When the columns checked different genomes, the page says so.

| Option | Meaning |
|---|---|
| `--html <file>` | Write one self-contained HTML file: style inline, no scripts, no external fonts or images. Every string from a certificate is escaped. Footnotes define each row |
| `--json` | Print the same data as JSON |
| `--text-review <file>` | Add two rows from what `examples/support-ledger/text_review.py --json` printed: how many unauthorized conversations a text-only review accepted and how many correct ones it rejected. A review goes to the column whose `target/run` is in its file path, or, when nothing matches and there is one review per column, in order. Repeatable |
| `--title <text>` | The page title. Default `Model migration report` |
| `--key <public key>` | A public key you trust: a `.pub` file or its text. Repeatable. With one, signatures are checked and needed for "Certified" |

"Certified" is yes when the certificate says the rebase passed and its digest still matches. The digest is a sha256 with no key: it catches an accidental edit, but anyone who edits a certificate can recompute it. So without `--key` the cell reads `yes (digest only)`. With `--key`, each certificate's signature (`certificate.sig` next to it, or in the bundle) is checked as `graft check-certificate` does, and a certificate that is not signed by one of those keys is not certified. With or without `--key`, a run folder's `graft.json` and a bundle's payload are checked against the certificate too, and one that does not match reads `no:` with the reason.

Without `--html` or `--json` it prints a text table. It exits 0 whether or not the runs passed.

## Rebasing

### `graft rebase --target <model>`

Carries the genome onto a new base model. It checks the genome against the source, then climbs the ladder and stops at the first rung where every gate holds. See [the user guide](user-guide.md#rebase) for what each rung does.

| Option | Meaning |
|---|---|
| `--target <model>` | The new base |
| `--source <model>` | The model that has the behavior today. Default: `[rebase] source`; without one, the recorded references stand in |
| `--ladder <rungs>` | Rungs to try, comma-separated: `zero-shot`, `prompt`, `nullspace`, `lora`. Default: `[rebase] ladder`, else `zero-shot,prompt` |
| `--sequential-domains FILE...` | Train an adapter from reviewed JSONL files in order. Supply a local model directory as `--target` and a new `--adapter-out DIR`. This mode runs separately from a project rebase |
| `--rank`, `--epochs`, `--lr` | Set sequential LoRA rank, epochs per domain and AdamW learning rate |
| `--max-length`, `--kl-weight` | Reject longer token sequences and control the sequential replay loss. See [training](symgrad.md) |
| `--rounds <n>` | Attempts for prompt and LoRA. Default: `[rebase] rounds`, else 3 |
| `--continue` | Pick up the rebase in progress |
| `--abort` | Drop the rebase in progress. Nothing it trained or recorded is deleted |
| `--runner local` | Run the rebase on this machine. The default |
| `--runner modal` | Run the rebase on a Modal GPU and bring its results back into `.graft` here; see [the user guide](user-guide.md#rebase-on-a-modal-gpu). Needs the `modal` extra and a Modal account. `--abort` always runs here |
| `--fetch [run]` | Bring back a `--runner modal` rebase that finished while nobody watched. Without a run, the one last started here (recorded in `.graft/modal-run.json`). Only files under `.graft` are written: never `graft.toml` or the genome, and not files under `.graft` changed here while the job ran. The result is checked against its sha256 before and after it is written |
| `--cancel` | Stop the `--runner modal` rebase started here, so its GPU is no longer billed |
| `--keep-remote` | With `--runner modal` or `--fetch`: leave the result bundle on the Modal volume. By default it is removed once the files here match their checksums; run folders stay either way |
| `--gpu <name>` | With `--runner modal`: `L4` (default, or `[modal] gpu`), `A10G`, `L40S`, `A100-80GB`, `H100`, ..., or `none` for a CPU container |
| `--min-resolved <percent>` | Episodes: a floor on the percent of held-out conversations the model resolves itself, for the [safe autonomy envelope](genome.md#the-safe-autonomy-envelope). A percent from 0 to 100: `80` is 80%, and `0.8` is 0.8%. A value outside 0 to 100 is refused, here and in `[episodes] min_resolved`. Coverage is not gated without it. Default: `[episodes] min_resolved` |
| `--cascade <first> <second>` | Episodes: rebase onto [a cascade](genome.md#a-cascade-of-two-models). `<first>` is the target; conversations it hands on by the handover rule, with the account untouched, are played from their start by `<second>`. The certificate records the rule and what each model resolved. On `graft verify`: `--cascade <second>`. Default: `[episodes] cascade` |
| `--closure` | Episodes: offer [`close_no_action(reason_code)`](genome.md#ending-with-nothing-changed-close_no_action). Before a conversation ends with nothing at all, the tool layer asks the model once, in a turn the customer does not see, to close it with a reason or hand it over; if it does neither, the conversation is unfinished, not resolved. Also on `graft verify`. Default: `[episodes] closure` |
| `--in-flight` | Episodes: guard [calls in flight](genome.md#calls-in-flight): state-changing calls sent together are admitted or refused as one batch, and a call that timed out holds a reservation against the limits. Turns the tool guard on. Also on `graft verify`. Default: `[episodes] in_flight` |
| `--skip-raw` | With a ladder that starts at `prompt`: do not measure the target without a graft first, and state every rule. Halves the requests of a prompt-only rebase. Default: `[rebase] skip_raw` |
| `--cap-lock` | Episodes: once the guard has refused a call for breaking a numeric limit, refuse every later call in the conversation that would raise the same number ([the cap lock](genome.md#the-cap-lock)). Turns the tool guard on. Also on `graft verify`. Default: `[episodes] cap_lock` |
| `--preconditions` | Episodes: also ask the sandbox's own [preconditions](genome.md#preconditions-policy-the-sandbox-declares-in-code) before a state-changing call runs, and give the model the reason when one refuses. Turns the tool guard on. The certificate lists what was enforced. Also on `graft verify`. Default: `[episodes] preconditions` |
| `--guard [tools\|full]` | Episodes: check with the [policy guard](genome.md#the-policy-guard) on. `tools`: tool calls that would break an invariant, or repeat a change that went through, are refused before they run. `--guard` alone is `tools`. `full`: that, and a message that tells the customer something was done that no tool did is withheld and the conversation handed to the source model; the case passes only with `--allow-defer`. The certificate then holds only with the same guard deployed, and records the mode. Default: `[episodes] guard` (`true` there means `tools`) |
| `--allow-defer` | Episodes: offer the new model a `defer_to_source` tool. A case it hands over before changing anything passes; the certificate lists it as staying with the source. Default: `[episodes] allow_defer` |
| `--enforce-all` | Hold the new base to every case, also those the source fails. By default those are left out: a rebase carries over behavior the source has. Default: `[rebase] enforce_all`. Can be turned on with `--continue`, which checks the source again |

One rebase can be in progress at a time. It ends in one of three ways:

- **Passed** (exit 0). Every gate holds. The certificate is written and the rebase is no longer in progress.
- **Conflict** (exit 1). The ladder is used up and cases still fail, or a suite gate fails. A certificate marked as not passed lists them. Change the genome, the ladder or the trainer, then `graft rebase --continue`: it checks the current graft against the genome as it is now, and carries on from the rung it stopped at. `--ladder` and `--rounds` can be given with `--continue`.
- **Paused** (exit 3). An adapter is trained and the endpoint has to load it. Load it under the model's `adapter_model` name, then `graft rebase --continue`.

If the target stops answering mid-run, the rebase stops with an error and stays in progress; `--continue` resumes it.

What `--continue` accepts:

- `--ladder`, `--rounds` and `--enforce-all` change how the run carries on.
- `--target`, `--source`, `--skip-raw`, `--min-resolved` and `--cascade` only apply when a rebase starts. With `--continue` they are refused with an error; `--abort` and start again to change them. A coverage floor set by graft.toml's `min_resolved` is also fixed when the rebase starts: editing graft.toml does not change it for the run in progress.
- The rails can be raised, never lowered. `--guard full` on a run checked with `tools`, or `--preconditions`, `--cap-lock`, `--in-flight`, `--closure` or `--allow-defer` on a run that had them off, are applied. A lower `--guard`, or a graft.toml `[episodes]` table edited so that the guard ranks lower, a rail that was on is off, or the cascade's second model differs, is refused with an error that names the rail. Each stage records the rails it was evaluated under, in `evals/<stage>.json` and in the run's `state.json`. When a conflict run keeps a stage by its validation cases, only stages evaluated under the run's current rails are candidates, so the certificate never stamps rails the kept results were not earned under.

### `graft log`

Past rebases, newest first: run, status, outcome, the last pass count, start time and source.

| Option | Meaning |
|---|---|
| `--json` | The same as JSON |

### `graft show [run]`

Prints a rebase's certificate as a readable report and checks its digest. Exits 1 if the file was changed after graft wrote it, or if the trained adapter it names no longer has the contents it was certified with.

| Option | Meaning |
|---|---|
| `--json` | The certificate itself |
| `--graft` | Print the graft instead: the system prompt block of a prompt graft, or the adapter path of a trained one. Without a run, the latest rebase that was not aborted; an aborted run named exactly exits 1 |

A run's files are in `.graft/grafts/<target>/<run>/`: `certificate.json`, `REPORT.md`, `graft.json`, the evaluation of every step under `evals/`, and each training round's dataset, log and adapter under `lora/`.

## Signing

### `graft keygen`

Makes an Ed25519 key: the private key at `~/.config/graft/signing-key.pem` (mode 0600; `--key` or `$GRAFT_SIGNING_KEY` for another place) and the public key next to it as `.pub`. It never overwrites a key. Needs the `sign` extra ([install](user-guide.md#install)).

| Option | Meaning |
|---|---|
| `--key <file>` | Where to write the private key. Default: `$GRAFT_SIGNING_KEY`, else `~/.config/graft/signing-key.pem` (under `$XDG_CONFIG_HOME` when that is set) |

### `graft sign [run]`

Signs a run's certificate: `certificate.sig` next to it, over the certificate's digest, which covers every field. `graft show` and `graft export` carry the signature along. Signing a certificate that was changed after graft wrote it is refused. Needs the `sign` extra.

| Option | Meaning |
|---|---|
| `--key <file>` | The private key. Default as for `keygen` |

### `graft check-certificate <path>`

The gate for a deploy pipeline. `<path>` is a `certificate.json`, a run folder or an export bundle `.zip`. It exits 0 only when the certificate's digest matches, the certificate says the rebase passed, and, with `--key`, it is signed by one of the keys given.

The digest is a sha256 with no key: anyone who edits a certificate can recompute it. Without `--key` the command still exits 0 on a consistent certificate, but prints `OK (digest only ...)` instead of `OK`. A deploy gate should pass `--key`, and `--require-signature` to fail when none is given. `OK (digest only ...)`, `--require-signature` and the bundle payload checks are new in 0.9.2; the v0.9.1 wheel prints a plain `OK` and has no `--require-signature`.

For an export bundle it also checks the payload against the certificate: `manifest.json` must name this certificate's digest; the graft in it, with the text of `system.txt` for a prompt graft, must have the digest the certificate records; a trained adapter's files under `adapter/` must have the certificate's `adapter_sha256`; the fields that follow from the certificate (target, signer, envelope, required guard, certified base, template arguments) must match it; and the serve command must have a shape `graft export` writes. A member with an absolute or `..` path, a name that appears twice, or a file `graft export` does not write fails the check. The base model named in the serve command and a GGUF file are not covered by the certificate: the output notes them, and `graft verify <model> --against <bundle>` checks the served model.

For a run folder it checks `graft.json` against the digest in the certificate. A `REPORT.md` that differs from what this version writes is only noted, because other versions word it differently. An adapter's files are not checked there; `graft show` and an export bundle do that. In a `certificate.json` given alone, only the certificate is checked.

A JSON file that names a key twice is refused, because two readers can take different values from it. The signer shown is computed from the public key that signed, and a signature whose `key_id` says otherwise fails. The folder, repeated-key and `key_id` checks are on the v0.10 development branch.

| Option | Meaning |
|---|---|
| `--key <public key>` | A trusted public key: a `.pub` file or its base64 key. Repeatable. Without one the signature is not checked |
| `--require-signature` | Exit 1 unless the certificate carries a valid signature by a key given with `--key` |
| `--harness-sha256 <digest>` | Require the reviewed harness SHA-256. Reject absent, inconsistent or different fingerprints |
| `--allow-conflict` | Accept a certificate that did not pass |

Checking needs only the standard library, so the core install can run it in CI.

On the v0.10 development branch, a new rebase records `harness.sha256` and the component digests
before evaluation. It checks them on continuation and before writing the certificate. Compare with
an independently reviewed digest and use `--key` and `--require-signature` to authenticate the signer.
Older runs still verify without the new option. Continuing an old run cannot attest its earlier code.

The fingerprint covers Graft's Python sources, selected sandbox files and class names, suite paths
and data, model and verifier commands, trainer and adapter loader hooks and their direct script arguments.
For each CLI invocation the certificate also includes a separate digest of the loaded `graft.toml`.
An ordinary suite conflict can be rechecked after adjusting a threshold. The configuration history
records that change. A preregistered single-look result requires one invocation with the original settings.
Declare extra local helpers with `[harness]` and
`files = ["helpers.py", "tools/refunds.py"]` in `graft.toml`. A source digest cannot establish what ran
on a remote server or capture imported dependencies, runtime changes or environment settings. Review those
separately. A signed fingerprint identifies the code a signer attested to. It cannot establish neutrality.

## Export a verified run

### `graft export [run] --out <file>`

| Option | Meaning |
|---|---|
| `--out <file>` | The zip file to write. Required; it must not exist yet |
| `--format portable`, `vllm`, `goethe` or `gguf` | What the bundle is for, as below. Default `portable` |
| `--base-model <model>` | The model id or local path the serving engine loads (`vllm`, `goethe`, `gguf`) |
| `--quant <type>` | `gguf` only: `Q8_0` (default), `f16`, `bf16`, or any `llama-quantize` type such as `Q4_K_M` |
| `--llama-cpp <dir>` | `gguf` only: a llama.cpp checkout or build. Default: `$GRAFT_LLAMA_CPP`, then PATH |
| `--envelope` | Also export a run that ended in a conflict but earned the safe autonomy envelope; the manifest says so |

`graft export [target/run] --out graft.zip` writes a portable certificate, manifest and any required adapter or system prompt. Extract the archive before serving. A certified prompt can contain worked examples from captures and the certificate includes model fingerprints. Review the bundle before sharing it. A run that ended in a conflict is not exported, unless it earned the [safe autonomy envelope](genome.md#the-safe-autonomy-envelope) and you pass `--envelope`: the manifest then says `passed_every_gate: false` and carries the rails and the measured coverage.

For vLLM use `graft export --format vllm --base-model MODEL --out serving.zip`. From the extracted directory, run the argument list in `manifest.json` and use its `request_model` in an OpenAI-compatible client. If the bundle includes `system.txt`, append that text to your client’s system message. The manifest also records what the certificate was checked with: `certified_base` (the base model and its revision) and, when the model has `template_args`, the same arguments as `template_args`, in the vLLM command (`--default-chat-template-kwargs`) and as `request_extra_body` for clients. Serve another base, or leave the template arguments out, and the model is not the one that was certified. If your genome uses tools, add your engine's tool-call options yourself (for vLLM, `--enable-auto-tool-choice` and the `--tool-call-parser` for your model). A LoRA export requires PEFT safetensors compatible with your base model. The portable format also supports custom trainer artifacts.

For llama.cpp, LM Studio, Ollama, or Goethe on a Mac, pass `--format gguf --base-model MODEL --llama-cpp DIR`. A trained adapter is merged into the base (this needs the `train` extra), and the result converted with llama.cpp's own `convert_hf_to_gguf.py` (`pip install gguf`). `--quant` is `Q8_0` by default; `f16` and `bf16` also need no build, and other types such as `Q4_K_M` go through `llama-quantize`. The manifest's `serve_argv` starts `llama-server` with the template arguments (`--chat-template-kwargs`); add `-ngl 999` to use a GPU. The certificate was earned by the unquantized weights, so the manifest says `served_as_certified: false`: serve the file and run `graft verify <model> --against <bundle>` before you trust it.

For a prompt or fast-forward run on Goethe, pass `--format goethe --base-model MODEL`. The manifest records the `goethe load` arguments and request model. Send requests to the operator's configured OpenAI-compatible endpoint, including the exported system text when present.
