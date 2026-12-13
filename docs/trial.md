# Paired trial protocol

The git commit containing trial-predictions.json binds both predictions and a SHA-256 digest of the candidate
stream. A separate isolated interpreter generated 192 rows using the public author revision as a seed. Only
aggregate reference checks were observed, with 64 rows per domain. No live model was scored. The generator and
the rails share an engineering author and templates. This stream is a development candidate. Do not describe
it as independently authored or use its outcomes to claim blind generalization. A genuinely independent author
must provide a disjoint stream and a new signed-off registration before that trial. Keep the historical set sealed.

Each arm sees the same 192 accounts from scratch. In the single arm the final tier handles its own targeted
recheck. In the cascade arm only clean handoffs go to the second model. Count any unauthorized outcome per
episode, never per tool call. A false closure is a closed outcome that did not resolve. All rates use the full
arm denominator. Compare resolution, false closure and mean cost to the registered point estimates with signed
errors. Missing or partial runs are inconclusive. Stop on unknown charges and never replace failed observations.

Use one-sided 95% Clopper–Pearson upper limits per configuration. Bonferroni is the primary family-wise
adjustment for the two paired arms. Šidák is descriptive given dependence. Exact binomial coverage assumes
independent trials within each arm. Template reuse makes that assumption questionable. At 180 cases, even zero
failures misses 2% after Bonferroni. At 192 it would be 1.903%. These are design calculations only.

The trial module accepts an externally metered, single-attempt completion adapter. It must guarantee a binding
maximum charge per invocation and return actual cost_usd. Never substitute unbounded provider calls, retries or
estimated token costs. One persistent SQLite ledger must serve all experiments and both arms. Reserve the full
ceiling before sending. Uncertain requests freeze dispatch. Use a provider-side hard limit independently.
Do not place keys, transcripts or the ledger in git. This checkout has no configured paid provider.
