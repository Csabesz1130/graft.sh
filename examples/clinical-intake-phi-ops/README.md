# clinical-intake-phi-ops

Run `graft audit-policy examples/clinical-intake-phi-ops` from the checkout. The fixture schema and boundary generator live in
`audit.py`. The sandbox class in `graft/domains.py` is exposed as `sandbox.py:Sandbox`. Supply trusted initial
state to one Guard per session. Use only synthetic records. The pack models decisions and state changes
in memory. It cannot deliver pages, contact patients, execute infrastructure changes or move funds.

This exercise uses invented records. The simulated service compares two attributes, date of birth and ZIP.
An initial `verified` flag cannot unlock access. Reconstructing the session requires verification again.
A trusted `red_flag` restricts the available actions to an explicit escalation. A flag by itself does not
count as a completed handoff. Keep all real patient data and clinical decisions out of this exercise.
