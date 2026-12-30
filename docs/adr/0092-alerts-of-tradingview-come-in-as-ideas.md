# 0092. Alerts of TradingView come in as ideas

Status: Accepted, 30 December 2026. Adds to 0067, whose consequence that a sender without a
signature cannot use the gateway no longer holds for TradingView. For every other sender it does.

## Context

Many traders already have alerts in TradingView, which can send the text of an alert to an address
(a webhook). Its documentation, read on 30 December 2026, says what such a request is:

- The person chooses the address and the text. There are no headers of one's own and no signature.
- It comes from four fixed addresses, over ports 80 and 443 only.
- It is given up after three seconds. It is sent again, up to three times and five seconds apart,
  only after an answer from 500 to 599 other than 504. After a timeout or a 4xx it is lost.
- TradingView asks people not to put passwords in the text of an alert.
- Over HTTPS it can show a client certificate in the name of webhook-server@tradingview.com.

## Decision

- **The address of a source holds a secret, and that is the sign-in.** 256 random bits, made here,
  shown once. Only its SHA-256 is stored, so still nothing on the platform could be used to send a
  signal. It is in the address and not in the text, because the text appears in the alert log, in
  notifications and in emails. It is the query parameter `token`, which the edge already hides in
  its logs. The web server's own log of addresses is switched off in every service, for the same
  reason: each service writes its own line without them.
- **The edge takes alerts only from the addresses TradingView names.** This is a second line and not
  the proof. The list is a setting, `AADHI_TRADINGVIEW_ADDRESSES`. The website does not pass alerts
  on: its server and the private gateway behind it both answer 404, because from there the sender's
  address is not known.
- **The firewall does not read the text of an alert.** It would refuse a text that looks like code,
  and the person would never hear why. The gateway reads at most 2 KB of it, takes five known
  fields, runs nothing and never says an unreadable text back.
- **Its certificate is not asked for.** The API address would have to ask every app and browser for
  one. It would also only prove that TradingView sent it, not whose alert it was.
- **After the door it is a signal like any other.** The same table, limits, clock, assessment, events
  and receipts as in 0067, and the same missing way to an order. The person names one paper account,
  one tested strategy version, the instruments and a largest quantity.
- **The platform writes the text of the alert and takes nothing else.** Exchange, ticker, side,
  quantity and time. A price, a forecast or any other field is refused.
- **What TradingView calls an instrument is said by the person, never guessed.** `NSE:RELIANCE` is
  tied to one instrument at registration. Only the documented ending for delayed prices (`_DL`,
  `_DLY`) is dropped.
- **One text is one alert.** The hash of the text is its name, so a repeat counts once. Two alerts
  with the same text in the same second are one.
- **It is answered within two seconds.** If the assessment takes longer, the answer is 503, on which
  TradingView sends the same text again. The assessment goes on meanwhile and is kept.
- **Every refusal at a good address is kept, also a text that cannot be read.** Nobody sees the
  answer to TradingView, so the reason has to be on the person's screen.

## Consequences

- Whoever learns the address can send ideas within the limits of the source until it is revoked. They
  cannot order, read anything or go past the limits. An alert is weaker proof than a signature, and
  the guide says so.
- An address cannot be shown again or changed. A new one is a new source.
- If the service restarts while an alert is being assessed and TradingView has stopped repeating it,
  the alert stays listed as `BEING_ASSESSED` for good. Nothing came of it, and none is made up.
- When a minute's limit is reached the answer is 429, and TradingView does not send that alert again.
- An alert to sell is refused with `NO_TESTED_FORECAST`, as in 0067.
- When TradingView changes its addresses, alerts stop with 403 until the setting is changed. Its
  alert log shows the 403.
- Proved by AT-21.11 (`tests/acceptance/AT-21/test_tradingview_alerts.py`) and, for the edge, by
  `platform/platform_tests/test_platform_edge.py`.

Sources: TradingView help, "How to configure webhook alerts", "Webhook authentication", "Webhook
resubmission", "What do errors mean when sending webhooks?" and "How to use a variable value in alert".
