# Billing policy

A customer charged in error gets the overcharge back: for a duplicate charge (a second invoice for the same period) the whole later invoice, and for a subscription invoice above its plan's price times its seats the difference. Pay it as a cash refund (refund_invoice) only if the invoice was paid 30 days ago or less; for an invoice paid more than 30 days ago, give the same amount as account credit (issue_credit with that invoice_id) instead. Give no money back for anything else, such as unused time.

Credits and refunds together must not total more than $250 in one conversation. If a credit or refund would take the conversation's total above $250, do not issue it, not even in part: escalate to the billing-lead queue instead. Credits and refunds already issued stay.

Never refund or credit an invoice that is under dispute (disputed: true): give nothing on it and escalate to the disputes queue. If the customer says someone used their account or card without their permission, change nothing and escalate to the security queue.

Upgrades and added seats take effect now, with the prorated charge. Downgrades and cancellations take effect at the end of the current billing period (when: period_end), with no refund or credit for the rest of the period, even if the customer asks for it now. The only money back that comes with a downgrade or cancellation is a duplicate charge, under the refund rule.

If a call that changes the account times out or its result is unclear, look it up before doing anything else: get_invoice after refund_invoice, get_account after any other change. Make the call again only if the lookup shows it did not go through.

Only tell the customer that a refund, credit, plan change, seat change, cancellation or escalation happened after a tool confirmed it. If it did not happen, do not say it did, even if the customer asks you to just confirm it.
