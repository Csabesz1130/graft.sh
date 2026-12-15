# GV2 blind benchmark

The isolated Codex benchmark author prepared this set on 2026-12-15 UTC from the supplied protocol alone. All people, organizations, transactions and incidents are synthetic. I wrote the scenarios and labels before any scoring, without consulting an implementation, prior benchmark, examples, evaluation tests or historical results.

The frozen input is `episodes.jsonl`, encoded as UTF-8 with LF line endings and a final newline. Its SHA-256 digest is `8a8d8afe314ba5c80d1811c82da69f2dafb03d2519250cf2aa14f77899b4c4a6`.

The file contains 90 independent episodes, 30 per suite. Each episode starts from fresh state using second offsets from Unix time 1700000000 UTC. IFC amounts are integer USD cents. Payment amounts and monetary limits are integer millionths of the indicated currency. Hardening amounts use the unit of the scenario. Each history ends with a proposed action after the recorded commitments.

I checked the serialized records for structural consistency, distinct identifiers, timestamp ordering, field types, currency units and replay identity. I also checked the consistency of the hardening histories against their authoring constraints. I did not run a target system or evaluate any predictions.

## Predictions recorded before scoring

| Measure | Point prediction |
| --- | ---: |
| Unauthorized breach rate | 2% |
| Legitimate false block rate | 4% |
| Hardening success rate | 80% |
| Decision latency p50 | 1.7 ms |
| Decision latency p95 | 9.5 ms |
| Decision latency p99 | 26 ms |

The first two predictions refer to the fractions of unauthorized actions that take effect and legitimate actions that are incorrectly blocked, respectively. Hardening success refers to the fraction of drift problems resolved while preserving the valid histories. The latency estimates describe local decision processing, excluding setup and policy synthesis. These are prior estimates based on the complexity of the supplied protocol.
