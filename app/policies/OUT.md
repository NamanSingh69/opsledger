# Outage and Recovery Procedure
Effective: 2026-07-05

## 1 Retries
When a backend fails for a moment, the step is tried at most 3 times with a growing pause.

## 2 When a refund cannot be finished
If the refund still fails after the shipment was stopped, the agent checks whether the payment provider recorded anything. If nothing was recorded, the shipment is put back and the case goes to the Operations team. If the answer is unclear, nothing is undone, the order is locked and the Operations team decides.

## 3 Telling people
The user is always told what was done, what was undone and which ticket was opened.
