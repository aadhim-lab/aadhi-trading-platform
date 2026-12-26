# 0065. An organization signs in at its own identity provider

Status: Accepted, 26 December 2026

## Context

Requirement V3-05.02 names OpenID Connect identity at the edge, and sections 4.1 and 15.1 ask for
an enterprise's own identity provider. Until now everybody signed in with a password (ADR 0012).
The control service holds the platform's signing key and has no route to the
internet, and a provider can only be used by asking it.

## Decision

- **It takes the place of the password and of nothing else.** The authorization code flow with
  PKCE ends where the password step ends, in an `mfa_token`. The platform's own second factor
  follows, so a provider alone, or whoever takes it over, opens no account. That includes a member
  who has no authenticator yet: they are asked to sign in once with their password to set it up.
- **The operator connects a provider** to one organization's workspace with
  `aadhi_control.cli connect-sign-in`. An administrator cannot do it: whoever names a provider
  names an address that our server calls. The client secret is read from input and kept sealed.
- **A provider speaks for its own workspace only.** Members come in with a code that names the
  workspace. Nobody is sent to a provider by the domain of an email address, which anyone could
  claim. A person must be a member already; a provider creates nobody.
- **The first sign-in links** the provider's number for a person (`sub`) to the member with the
  same verified email address. After that only the number counts. A provider that leaves
  `email_verified` out is accepted only when the operator says that its administrators alone set
  addresses (`--emails-verified`). An address that is said not to be verified never is.
- **Each provider has its own return address**, which ends in its ID, and the operator registers
  no other there. An answer that comes back on another provider's address is refused before its
  code goes anywhere. With one address for all, a hostile provider could send a visitor on to the
  visitor's own provider and be handed that code (the mix-up attack, RFC 9700, section 4.4).
- **An answer belongs to one browser and one sign-in.** `state`, `nonce` and the PKCE verifier are
  new each time. The web app keeps the token of the sign-in in a cookie no script can read. A
  sign-in has one try and ends after ten minutes. Codes and states are not logged.
- **ID tokens** need a signature by a key the provider publishes, never `none` or a shared secret,
  and must name our client, the issuer, the nonce and an end.
- **One narrow way out.** `sign-in-relay` is a small program beside the control service. It passes
  encrypted connections to the hosts in `AADHI_SIGN_IN_HOSTS`, on port 443, and to no address of
  a private network. It holds no key and cannot read what it passes. No provider can take more than ten of
  its fifty connections, and an answer that is not complete after ten seconds is given up. The list is empty until an
  organization is connected; it is set in `server.env` on the server. Outside development the control service has no other way.

## Consequences

- Connecting an organization takes the operator: the command, and the provider's hosts on the list.
- The phone apps still take the password. A browser sign-in inside them is later work, and so are
  provisioning by SCIM (V3-06.01), sign-out that starts at the provider, and an organization that
  forbids passwords. Until then a person who left is removed in the workspace as well.
- It was tested with a provider written for the tests, which keeps the standard's rules. The first
  real provider should be tried with its organization before members are told.
