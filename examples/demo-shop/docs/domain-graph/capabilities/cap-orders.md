---
id: cap.orders
kind: capability
title: Order lifecycle and payment capture capability boundary
status: ACTIVE
owners:
  backend: [orders]
truth_sources:
  - docs/contracts/order-settlement-v1.md
---

# Orders Capability

## Endpoints (`[EXTRACTED]`)

| Endpoint | Handler | Purpose |
| --- | --- | --- |
| `@be-api:POST /api/orders` | `@be-java:OrderController#create` | Create a `PENDING` order from `OrderCreateReqVO` |
| `@be-api:POST /api/orders/{id}/capture` | `@be-java:OrderController#capture` | Capture payment once under row lock + version check |
| `@be-api:GET /api/orders/{id}` | `@be-java:OrderController#get` | Read single order snapshot |

## Related Nodes

- [[lineage/order-settlement]]
- [[ledgers/pending-and-drift-ledger]]
