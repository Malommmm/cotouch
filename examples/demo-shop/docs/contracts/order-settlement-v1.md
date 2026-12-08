# Order Settlement Contract (v1)

- **DEC-ORD-01**: An order can transition from `PENDING` to `CAPTURED` at most once; concurrent capture attempts must serialize via row lock + optimistic version.
- **DEC-ORD-02**: Once an order enters `CAPTURED`, `total_cents` is immutable across all API and scheduled reconciliation channels.
