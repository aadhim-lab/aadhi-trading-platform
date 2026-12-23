# 0007. One event envelope, owned topics, one canonical hash

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 13.2 defines the event envelope and topics; section 27 requires
hash-chained, signed decision events that an independent party can verify.

## Decision

- Every event is an `EventEnvelope`: ID, type, schema version, tenant, correlation and
  causation IDs, producer, event time, ingest time, partition key, sequence, classification,
  `simulated`, `replayed` and a typed payload.
- A topic has exactly one owning service. Only the owner may produce it.
- Topic names are `<domain>.<name>/v<n>`. A breaking change publishes a new version
  alongside the old one.
- Consumers deduplicate by `event_id` and detect gaps by `sequence` per partition key.
- A replayed event is marked `replayed: true` and must never cause an order.
- Hashes (intent hash, candidate hash, Passport event hash, audit chain) are SHA-256 over
  canonical JSON per RFC 8785, as implemented once in `aadhi_sdk.canonical`. Floats are
  refused. The canonical form is over the wire representation, so a verifier in any
  language can recompute it from the JSON it received.
- Passport signatures are Ed25519 over the canonical event (WP-09).

## Consequences

- Services write to their database and an outbox table in one transaction and publish from
  the outbox; this is each service's responsibility and uses the shared envelope.
- The schema registry for the beta is the generated `dist/events/` folder and the generated
  code; a registry service can be added without changing producers.
