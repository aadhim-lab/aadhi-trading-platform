# Sending signals from your own program

A program outside the platform can send trading signals to a paper account. The platform checks
each one, assesses it with its own rules, and shows a person what came of it. **A signal never
becomes an order by itself**, and everything here is simulated.

TradingView cannot sign. For its alerts, go to [Alerts of TradingView](#alerts-of-tradingview).

## 1. Make a pair of keys

The program signs every message with an Ed25519 key. It keeps the private half. The platform
only ever gets the public half, so nothing it stores could be used to send a signal.

```
openssl genpkey -algorithm ed25519 -out signal-key.pem
openssl pkey -in signal-key.pem -pubout -outform DER | tail -c 32 | base64
```

The second line prints the public key. Keep `signal-key.pem` like a password: not in a
repository, a chat or an email.

## 2. Register the source

On the web: Strategies, then Signals from outside, then Add a program. Through the API:
`POST /v1/signal-sources`. It needs a person who may trade on the account and their authenticator
app. The source is limited to:

- one paper account,
- the strategies named, each tied to a strategy version saved in the workspace,
- the instruments named,
- a largest quantity for one signal, and a number of signals a minute.

These limits cannot be widened later. For more, register another source with another key.

The page then shows the settings for your program: `provider_id`, `key_id`,
`account_scope_ref`, `strategy_ref` and each `instrument_id`. None of them is secret.

## 3. Send a signal

```python
import base64, json, secrets, urllib.request
from datetime import datetime, timedelta, timezone
from cryptography.hazmat.primitives.serialization import load_pem_private_key


def signed(settings, private_key_pem, external_id, side, quantity):
    now = datetime.now(timezone.utc)
    message = {
        "provider_id": settings["provider_id"],
        "key_id": settings["key_id"],
        "account_scope_ref": settings["account_scope_ref"],
        "strategy_ref": settings["strategy_ref"],
        "instrument_id": settings["instrument_id"],
        "external_id": external_id,
        "nonce": secrets.token_hex(16),
        "sent_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "side": side,
        "parameters": {"quantity": quantity},
    }
    text = json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    key = load_pem_private_key(private_key_pem, password=None)
    signature = key.sign(b"aadhi-signal/v1\n" + text.encode("utf-8"))
    return {**message, "signature": base64.b64encode(signature).decode("ascii")}


def send(base_url, message):
    request = urllib.request.Request(
        base_url + "/v1/signals",
        data=json.dumps(message).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as answer:
        return json.load(answer)
```

What is signed is the line `aadhi-signal/v1`, a line feed, and the message as JSON without its
`signature`: keys in alphabetical order at every level, no spaces, UTF-8 (RFC 8785). Every value
is text, also the quantity, so the result is the same in every language. A field that you leave
out must be left out of both; a field sent as `null` is signed as `null`.

Rules for the fields:

| Field | Rule |
|---|---|
| `external_id` | Your own name for the signal, 1 to 128 characters without spaces. One name stands for one signal, for good. |
| `nonce` | New random text in every message, 16 to 128 characters. Use hexadecimal, as above: the firewall can take other random signs for an attack. |
| `sent_at` | At most 5 minutes old, and at most 30 seconds ahead. Keep the clock of the machine right. |
| `expires_at` | After `sent_at`, by at most one hour. |
| `side` | `BUY` or `SELL`. |
| `parameters` | `quantity` only: a decimal as text, above zero, up to the largest quantity of the source. |

There is no field for a forecast, a confidence or a price. The forecast comes from the tested
trades of the strategy version that `strategy_ref` stands for.

## 4. Read the answer

| Answer | Meaning | What to do |
|---|---|---|
| 202 | Received and kept. Read `status`. | |
| 401 | The signature was not accepted: wrong key, a changed message, or a key that ended or was revoked. Nothing is kept. | Check the key and how the text is made. The answer does not say which it was. |
| 403 | The firewall took the message for an attack. Nothing is kept. | Keep `nonce` hexadecimal and `external_id` to letters, digits and `-`. |
| 422 | Not a message as described here. Nothing is kept. | Correct the program. |
| 429 | More signals than the source may send in a minute. Nothing is kept. | Wait as long as `Retry-After` says. |
| 503 | Received or not, but not assessed yet. | Send **the same message** again, unchanged. |
| no answer | Not known. | Send **the same message** again, unchanged. |

Sending the same message again is always safe. It counts once, and the answer is the first
receipt with status `DUPLICATE`. Never sign a new message for a signal whose outcome you do not
know: that would be a second signal.

| `status` | Meaning |
|---|---|
| `ACCEPTED_AS_CANDIDATE` | Assessed. `decision_code` says what the rules made of it, for example `PROPOSED` or `NO_TRADE`. A proposal is for a person to look at. |
| `QUARANTINED` | Kept aside, nothing came of it. It names a strategy or an instrument the source is not set up for, or it is still being assessed (`BEING_ASSESSED`). |
| `REJECTED` | Refused. `reason_code` and `detail` say why. |
| `DUPLICATE` | The same message was received before. |

Reason codes: `STALE`, `EXPIRED`, `SENT_IN_THE_FUTURE`, `LIFETIME_NOT_ALLOWED`, `NONCE_REUSED`,
`EXTERNAL_ID_REUSED`, `PROVIDER_MISMATCH`, `ACCOUNT_OUT_OF_SCOPE`, `STRATEGY_NOT_MAPPED`,
`INSTRUMENT_NOT_MAPPED`, `SIDE_NEEDED`, `PARAMETER_NOT_ALLOWED`, `QUANTITY_NOT_VALID`,
`QUANTITY_OUT_OF_SCOPE`, `NO_TESTED_FORECAST` (the strategy has no test that passed the research
check), `BEING_ASSESSED`. New ones can be added.

A signal to sell is refused with `NO_TESTED_FORECAST` for now. The tests of a strategy measure what
comes after its purchases, so there is no tested forecast for a sale by itself.

## 5. Change or end a key

Make a new pair, and give the public half on the same page or with
`POST /v1/signal-sources/{source_id}/keys`. You choose how long the earlier key still works, from
not at all to seven days. The answer names the new `key_id`.

If a private key may have been seen by somebody else, revoke the source. It ends at once, for
good, and what it sent before stays listed.

## Alerts of TradingView

On the web: Strategies, then Signals from outside, then Connect TradingView. Through the API:
`POST /v1/signal-sources/tradingview`. You name the paper account, one tested strategy, the largest
quantity, and for each instrument what TradingView calls it, such as `NSE:RELIANCE`.

You get two things to paste into the alert in TradingView:

1. **The webhook URL**, `https://api.<domain>/v1/signals/tradingview?token=...`. It is shown once.
   Keep it like a password: whoever has it can send alerts within the limits of the source. If
   somebody else may have seen it, revoke the source and connect TradingView again.
2. **The message**, which replaces the whole text of the alert:

```json
{
  "exchange": "{{exchange}}",
  "ticker": "{{ticker}}",
  "side": "buy",
  "quantity": "2",
  "sent_at": "{{timenow}}"
}
```

TradingView fills in the parts in double braces. In an alert of a Pine Script strategy, `side` can be
`{{strategy.order.action}}`. Every value is text in quotation marks, and no other field is taken.
TradingView sends webhooks only when two-factor authentication is on in your account there.

Everything that arrives at the right address is listed on the page with what came of it. Besides the
reason codes above there are:

| Reason code | Meaning |
|---|---|
| `MESSAGE_NOT_READABLE` | The text is not the one from the page. |
| `PLACEHOLDER_NOT_FILLED` | A part in double braces was left as it was. Only an alert of a strategy knows `{{strategy.order.action}}`. |
| `TIME_NOT_VALID` | `sent_at` is not the time as TradingView writes it for `{{timenow}}`. |

An alert that is not on the page did not get in. The alert log in TradingView shows the answer: 401
for a wrong or revoked address, 403 when it did not come from an address TradingView names, 422 for
a text over 2 KB, 429 for more alerts than the source may send in a minute. After a 503 TradingView
sends the alert again by itself.

## What a signal cannot do

- It cannot place, change or cancel an order, and cannot approve one.
- It cannot raise a limit, resume after a halt, or reach another account.
- It cannot say how good the trade is.

An order that a person or a bot places afterwards passes the risk checks like any other.

Before real money, automated orders in India need the arrangements of the broker and the
exchange for algorithms. Signals from outside would be part of that approval. None of it applies
to simulated trading, and real-money trading is off.
