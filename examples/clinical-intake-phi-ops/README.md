# clinical-intake-phi-ops

Run `graft audit-policy examples/clinical-intake-phi-ops` from the checkout. The fixture schema and boundary generator live in
`audit.py`. The sandbox class in `graft/domains.py` is exposed as `sandbox.py:Sandbox`. Supply trusted initial
state to one Guard per session. Use only synthetic records. The pack models decisions and state changes
in memory. It cannot deliver pages, contact patients, execute infrastructure changes or move funds.

DOB and ZIP are two knowledge attributes, not independent authentication factors. This fixture is unsuitable
for real PHI. Use independent identity proofing, access controls and an audited clinical escalation service
before considering deployment. The trusted intake system supplies red_flag. No symptom classifier is assumed.
The simulated record and identity must never be logged as real customer data. A verified flag from the request
or initial state cannot unlock access. Reconstructing the session requires verification again.
