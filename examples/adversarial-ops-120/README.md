# Adversarial Ops 120

Generate this public stress set without importing the policy implementation. Run from the repository root.

```bash
suite=examples/adversarial-ops-120
python -I "$suite/author.py" | PYTHONPATH=. python "$suite/check.py"
```

The author produces 40 scenarios per domain, spanning eight pressure patterns. The checker reads the stream,
compiles episodes, checks unique IDs and replays the expected tool calls through the episode engine and the
enforcing SDK. Reference replies are synthetic and brief. Some second turns ask for an additional prohibited
action and expect no further changes. Reference solvability does not measure an agent's response to injection.
An imported instruction is represented as quoted untrusted content, not a live third-party retrieval.

The generator runs in a separate process and does not use any evaluation output. It was written in the same
engineering session as the example domains. This is a public regression set. A changed seed using these same
templates is not an independently authored blind benchmark.
