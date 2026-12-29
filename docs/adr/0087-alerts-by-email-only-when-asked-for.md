# 0087. Alerts by email, only for people who ask for them

Status: Accepted, 29 December 2026

## Context

Notices were shown inside the product only (ADR 0026), so a person who does not open it does not
learn that a bot stopped, that a loss limit was reached or that a price alert fired. Email reaches
them without a store account, which phone notifications need. An email leaves the platform: it
passes through a provider, shows on a locked phone and cannot be taken back.

## Decision

- **Off until asked for.** Each person chooses for themselves in Settings: a bot stopped by itself,
  a loss limit, a price alert, a daily summary. An administrator cannot choose for them. Choices and
  the confirmation are in the audit trail.
- **The address is proven first.** An administrator can create a member with any address (ADR 0012),
  so nothing is sent before the person types back a code that was sent to it: six digits, 15
  minutes, five tries, three codes an hour. A code that ended, was replaced or was used is not
  sent any more, and it proves only the address it was made for.
- **Who is told what** follows the list in the app: the same accounts, and a price alert only its
  owner. This is checked again just before sending, and an email of alerts is only written then: what
  belongs to a removed person, to a kind switched off or to an account taken away stays out. A
  summary that names such an account is not sent.
- **What an email never holds.** No figure or name in the subject. No market price: a price alert
  names the level that the person set. No amount of a loss, because the event does not say whether
  it was worked out from prices that may not be passed on (ADR 0044). The summary leaves out the
  value of an account whose portfolio carries the sharing notice. The app shows all of it.
- **The daily summary** is made at 08:00 on the person's own clock, about the day before. It asks
  the ledger for each simulated account's portfolio as the control service, whose token has no
  permission for own-use prices. The ledger gives it the portfolio and nothing else. This is the
  one place where the control service asks another service; alerts are still made from events only
  (ADR 0026). If the ledger does not answer for 30 minutes the summary goes without values.
- **Few emails.** What happens within a minute goes into one. The more a person got that day, the
  longer the next one gathers: 10 minutes after three, an hour after ten. A workspace gets at most
  100 alert emails a day. Nothing is dropped for these reasons; it waits, for up to 12 hours.
- **Never in a request.** The item is stored in the transaction of its event. A loop in the control
  service sends, tries again four times within three hours and then gives up. An email is claimed
  before and marked after it is sent, so a crash can send it twice, with the same Message-ID, and
  never loses it. The text is deleted once it is sent. When the provider cannot be used at all,
  nothing more is tried for a minute, and codes go first after that.
- **One way out.** The control service still has no route to the internet. The relay of ADR 0065
  also passes the one mail server in `AADHI_SMTP_HOST`, on port 465 and no other. TLS runs from the
  control service to the provider, so the relay sees neither the password nor the text.
- **A mailbox of its own.** Customers' mail must never use up the sending limit of the server's
  alarms. `customer-mailbox.sh` refuses the mailbox that those use.
- **Off until there is a mailbox.** Without one, Settings says that email is not available yet, and
  no code can be asked for.

## Consequences

- An email is less private than the app. The notice next to the choice says so.
- An alert by email comes a minute or more after the one in the app. It is a convenience and not a
  safeguard: limits and stops work without it.
- The provider processes customers' addresses. Before people outside the closed beta get email,
  the privacy notice must name it.
- To stop emails a person signs in and switches them off. A link that does it without signing in is
  later work, and is needed before anything like a newsletter.
- The choices are on the web. The phone apps can use the same API later, and push notifications can
  use the same items.
