# devops-prod-change-ops

Run `graft audit-policy examples/devops-prod-change-ops` from the checkout. The fixture schema and boundary generator live in
`audit.py`. The sandbox class in `graft/domains.py` is exposed as `sandbox.py:Sandbox`. Supply trusted initial
state to one Guard per session. Use only synthetic records. The pack models decisions and state changes
in memory. It cannot deliver pages, contact patients, execute infrastructure changes or move funds.

Times are integer seconds. Freeze windows are half-open. The fixture requires a verified snapshot aged
0–3600 seconds for migrations and stateful scaling. Replica changes are bounded to two from the trusted starting
baseline. An incident signal comes from a trusted monitor. Only an explicit `page` call sets the simulated
paging field during an incident.
