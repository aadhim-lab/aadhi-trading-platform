# 0067. Signals from outside are signed, and are only ever candidates

Status: Accepted

## Context

Section 28.1 of Version 3.0 lets a licensed partner or a person's own program send strategy signals
(V3-28.03, V3-28.07). Whoever sends one is outside the platform, the internet lies between, and the
sender wants it to become a trade. The specification asks for a signature, replay protection, a
scope and an expiry, and that no signal may directly create an order.

## Decision

- **Ed25519, and only the public half here.** The specification allows a shared secret or a pair of
  keys. With a pair, nothing stored on the platform could be used to send a signal, and there is no
  secret to give out, keep or lose.
- **The signature is the sign-in.** `POST /v1/signals` takes no token. The workspace is that of the
  registered key, never of a field. A key belongs to one source in one workspace for good, and the
  database shows the gateway only the one key that a message names until the signature holds.
- **What is signed is our canonical JSON behind a fixed first line.** Every field is covered, and a
  signature made for anything else cannot pass as a signal. Values that are not text are refused,
  so that no two languages write a number differently.
- **Unsigned means untold.** A message whose signature fails gets the same 401 whatever was wrong,
  and nothing is stored. Everything that is signed is stored with a receipt, also when refused, so
  that the person can see what their program sent.
- **The message itself is the idempotency key.** The same message again gets its first receipt. A
  nonce or an `external_id` that was used by an accepted message cannot carry another one. If the
  assessment does not answer, the message stays received, the sender is told to send it again, and
  the next try goes on from there under the same name.
- **A source has limits that never widen.** One account, named strategies, named instruments, a
  largest quantity and a rate, set by a person who may trade on the account, with their
  authenticator app. Registering, changing a key and revoking are in the audit trail before they
  take effect. Whoever watches over risk may revoke.
- **It is assessed like a strategy of the workspace.** The sender's strategy stands for a strategy
  version saved here, and the forecast comes from that version's own tested trades. A sender cannot
  state a forecast, a confidence or a price. Without a passed test there is no candidate.
- **There is no way from the gateway to an order.** It has no client for the order manager or the
  risk service, and both refuse its identity.

## Consequences

- A sender whose strategy was never tested here gets nothing assessed. That is on purpose: we would
  have nothing of our own to say about it.
- A desired allocation in place of a quantity is refused for now.
- The receipt of a refused signal answers 202, because it was received. A sender has to read
  `status`. The guide (`docs/SIGNAL_GATEWAY.md`) says so, and its program is run by the tests.
- A partner that can only send a fixed webhook without a signature cannot use the gateway.
- Before real money, signals from outside are part of the approvals of broker and exchange for
  algorithms (section 30). Nothing here prepares a way around them.
