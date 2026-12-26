# 0063. A firewall reads every request from the internet first

Status: Accepted, 26 December 2026

## Context

Version 3.0 section 5.1 asks for a web application firewall (WAF) at the edge. The edge proxy
(ADR 0017) had transport encryption, a routing table made from the contract, size and time
limits and rate limits, but passed on whatever a routed request contained. The services
validate every request against the contract and are tested against hostile input (AT-09.01),
so the firewall is a second line: for a mistake in a service, and for the libraries below it.

A hosted firewall in front of the server would see every password and token in clear, costs
money and needs an account. It also stays possible later.

## Decision

- **OWASP Coraza with the OWASP Core Rule Set** runs inside the edge proxy, on the website's
  and the API's address. Both are compiled in, so an image has exactly one version of the
  rules, and an update is a release that has passed the tests.
- **It refuses, it does not only watch.** Rule level 1, threshold 5: one critical finding is
  enough. The answer is 403 with the usual problem body; a body that cannot be read as what it
  says it is gets 400.
- **Text that people write** (names, notes, descriptions, reasons, questions) is not checked by
  the SQL and command rules. "Select the top 5 from the list; update weekly" is a sentence
  here. The services pass text to the database only as a parameter. Passwords are not checked
  at all: any text is a good password. Uploaded trade files are not searched; their
  form fields and names are.
- **Answers are not read.** That would hold back every page, and AT-09.01 already checks that
  the services say too little to an attacker.
- **It logs a rule number, not the text.** The Core Rule Set would log what it matched, which can
  be personal. Rule numbers 1000920 to 1000942 name the kind of attack.
- **The private gateway** between the web server and the services has no second firewall: what
  the browser sent was read at the website's address.

## Proof

`tests/acceptance/AT-09/test_firewall.py` runs the proxy as it is deployed. Every request of a
busy organisation, signing in included, goes through it on both addresses and none may be refused,
so a new operation is covered when it gets its walk. The browser tests run behind the same proxy.

## Consequences

- A person can be refused wrongly. They see "Refused by the firewall"; the log has the rule. The
  fix is a line in `platform/edge/waf.caddy` and the sentence in the test.
- The proxy needs about 100 MB of memory instead of 30; its limit is now 384 MB.
- It reads a whole body before a service sees any of it. Bodies over 256 kB wait in the
  container's 64 MB of temporary space, so many large uploads at once are refused with an error;
  other requests are not affected.
- It does not replace the independent penetration test, and it does not stop a flood that fills
  the server's line.
