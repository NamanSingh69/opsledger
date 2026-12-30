# Approval and Execution Policy
Effective: 2026-06-01

## 1 Human confirmation
Every action that changes data, such as a refund or a cancelled shipment, needs a confirmation click by a person. A sentence in the chat is not a confirmation. Opening a ticket for a person changes no order and no money, so it needs no click.

## 2 No double execution
Each approved action carries one idempotency key. A repeated click or a network retry with the same key returns the first result and never pays again.
