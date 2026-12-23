# 0008. Identifiers, time and idempotency

Status: Accepted, 23 December 2026

## Decision

- **Identifiers** are `<prefix>_<26 characters>`: a registered entity prefix and a UUIDv7
  in lowercase Crockford base32 (`aadhi_sdk.ids.new_id`). They sort by creation time and
  carry no other meaning. Prefixes are registered in one table so they stay unique.
- **Time** is RFC 3339 in UTC on the wire. Evidence records keep event time and knowledge
  time apart to prevent look-ahead. Display time zones are a client concern.
- **Idempotency.** Every change needs an `Idempotency-Key` header; the service factory
  refuses a change without one before it reaches a handler. The same key with the same body
  returns the original result; with a different body it returns `IDEMPOTENCY_CONFLICT`.
  The generated TypeScript types make a missing key a compile error. Storing and replaying
  results is done by a shared helper that WP-02 adds with the database session.
- **Orders** are additionally unique by account and `client_order_id`; **fills** by venue,
  account and venue execution ID (Version 3.0 section 13.2).
- **Optimistic concurrency** on policy and configuration uses `ETag` and `If-Match`.
- **Errors** are `application/problem+json` with a stable `code` from the `ErrorCode` enum
  and a `trace_id`. Unhandled errors return `INTERNAL` and never leak details.
- **Pagination** is by opaque cursor: `?cursor=&limit=` returning `items` and `next_cursor`.
