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
  at all: any text is a good password.
- **What it reads is small.** The rules need about 15 ms of a processor for each kB, so a request
  of 10 MB without an account could have kept the server busy for more than a minute. It reads
  bodies up to 32 kB (8 kB for signing in), 500 values and an address of 4 kB, and refuses more.
  One address may send 100 changing requests a minute, about a third of what the proxy can read, and the proxy gets two processors at most.
- **Four documents written by programs are not read**, because they may be large: a trade file, a
  broker's statement, an exported record sent for checking and a list of instruments. Their services read every field
  strictly.
- **Rules for PHP and Java are left out**, since nothing here runs either, and so are cookies: the
  only ones are the web app's own, which it seals and checks.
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
- An operation whose contract allows more than 32 kB or 500 values is refused by a test until it
  gets a smaller limit or a rule of its own.
- It does not replace the independent penetration test, and it does not stop a flood that fills
  the server's line.
