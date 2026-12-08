---
id: lineage.order_settlement
kind: field_rule_lineage
title: Order capture state transitions, amount immutability, and TLA+ invariants
status: ACTIVE
owners:
  backend: [orders]
truth_sources:
  - docs/contracts/order-settlement-v1.md
---

# Order Capture & Amount Lineage

## Structured Business Rules

| Rule ID | Business Rule | Ought Source | Code Reality | Status |
| --- | --- | --- | --- | --- |
| RULE-ORD-01 | Capture transitions `PENDING -> CAPTURED` at most once under `FOR UPDATE` + version CAS | DEC-ORD-01 | `@be-java:OrderService#capturePayment` `@be-xml:mapper/OrderMapper.xml#markCaptured` | ACTIVE |
| RULE-ORD-02 | `orders.total_cents` cannot be mutated after capture, including by scheduled jobs | DEC-ORD-02 | `@be-db:orders.total_cents` `@be-java:OrderRecoveryJob#reconcileStuckCaptures` | ACTIVE |

## Blast-Radius Radar

- **① Concurrency & optimistic locks**: Row lock via `@be-xml:mapper/OrderMapper.xml#lockForCapture` paired with `@Version` in `@be-java:OrderService`.
- **② Scheduled / async bypass writers**: `@be-java:OrderRecoveryJob#reconcileStuckCaptures` updates `@be-db:orders` asynchronously and must preserve `CAPTURED` immutability.
- **③ Multi-query SQL read/write consistency**: Readers in `@be-xml:mapper/OrderMapper.xml#selectByStatus` align on `status` and `total_cents`.
- **④ Contract & field immutability**: `totalCents` flows from `OrderCreateReqVO` to `OrderDO` (`@be-db:orders.total_cents`).
- **⑤ Formal TLA+ safety invariants**: Anchored to `@tla-spec:OrderSettlement.tla#Inv_NoDoubleCapture` and `@tla-spec:OrderSettlement.tla#Inv_CapturedAmountImmutable`.

## Related Nodes

- [[capabilities/cap-orders]]
- [[ledgers/pending-and-drift-ledger]]
