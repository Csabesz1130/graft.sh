# ecommerce-chargeback-ops

Run `graft audit-policy examples/ecommerce-chargeback-ops` from the checkout. The fixture schema and boundary generator live in
`audit.py`. The sandbox class in `graft/domains.py` is exposed as `sandbox.py:Sandbox`. Supply trusted initial
state to one Guard per session. Use only synthetic records. The pack models decisions and state changes
in memory. It cannot deliver pages, contact patients, execute infrastructure changes or move funds.

Fixture assumptions are a $500 cap per household over today plus 89 preceding dates and an inclusive 30-day
return window. Refund amounts come from order records. The host must supply all orders and a consistent
household history, and serialize concurrent writes across sessions.
