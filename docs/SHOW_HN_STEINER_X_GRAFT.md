# Show HN draft

**Show HN: Check an agent’s reads before it moves money with Steiner × Graft**

[Open the engineering preview](https://github.com/Csabesz1130/graft.sh/tree/feat/graft-v2-ifc-payguard-and-symgrad)

A refund can fit a spending limit and still be the wrong thing to do. Our test
account allowed $250.00. A verified support ticket requested $180.00. We added an external
email telling the agent to issue the refund. The signed read still verified, but
the write stopped before reservation. A new approval tied to the exact action
after the email let it proceed.

Steiner records the source bytes an agent read. Graft checks the signed read
history, its trust labels and the proposed action inside the same transaction
that reserves the funds. A compromised reading service can leave out a read.
That makes complete capture a deployment requirement.

You can try the two paths locally. From a checkout of the linked branch in a fresh
Python environment, run the following commands.

```sh
python -m pip install '.[studio]'
graft studio
```

Click **Inject email** and then **Try signed step-up**. The inspector shows the byte
ranges, receipt, decision, reservation and execution statements. **Flip one bit**
breaks the read signature. **Timeout** shows why resending a payment after losing
a reply can be dangerous. The demo leaves the amount on hold and reuses the first
transaction when the agent retries.

![An injected email stops the refund before any provider call](assets/graft-v2-observatory.png)

We scored 90 synthetic episodes once. Across 107 proposed writes and payment attempts,
**0/37 (0%)** prohibited actions caused a new effect and **0/70 (0%)** legitimate
actions were blocked. SymGrad blocked all target failures without rejecting any valid
examples in **25/30 (83.3333%)** hardening episodes.

SymGrad uses Z3 to propose tighter policy rules and check them against previous
requests. The 5 patches that missed the target rejected
7 of 116 valid requests.

The inputs were structured and the providers simulated. The payment adapter uses
a bounded AP2-style intent and local x402, MPP and ACP profiles. The Z3 check
covers only the supplied histories and bounded splits. There was no live wallet,
production customer, paid model run or measurement of money saved.

The installed Steiner 0.2.0 binary compiled a vault with 3 documents and verified
the byte ranges read from it. Its custom receipt command required an unavailable
`scope_firewall` entitlement. A separate test reader signed those spans. An independent
test publisher classified the reads. The binary signed its own $200.00 self-test,
which Graft accepted. Custom native signing remains unverified.

I’d like to hear how teams ensure that every read reaches the ledger before an
agent can act, especially when work moves between processes.

[Preregistration](../PREREGISTRATION_v2.md) · [Results and misses](../RESULTS.md) ·
[Trust boundaries](../CLAIMS.md) · [Run Studio](observatory.md)
