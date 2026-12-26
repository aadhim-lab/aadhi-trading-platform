# 0060. What checking an exported record covers

Status: Accepted

## Context

COMP-27.5 (V3-27.06) asks for a verification program and for tests with, among others, an expired
entitlement and a revoked artifact. Neither term is defined there, and neither names something the
platform has under that name.

## Decision

- **An expired entitlement is access to an account that has ended.** The right to a record is the
  right to its account. It ends when an administrator takes the account away; nothing gives it an
  end date. AT-19.15 takes it away and shows that no file and no new export is handed out. It
  reaches the services with the next access token, at most 10 minutes later. An export itself does
  run out, after 24 hours (AT-19.13).
- **A revoked artifact is a revoked signing key.** A record is never revoked. A mistake in it is
  corrected by a later event. When a key is revoked, every record signed with it fails the check,
  with that reason.
- **A copy that was handed out stays checkable.** The program works offline with the file and the
  public keys, so it cannot know whether its holder may still see the account.

## Consequences

- If access with an end date is ever added, V3-27.06 needs a scenario for it.
