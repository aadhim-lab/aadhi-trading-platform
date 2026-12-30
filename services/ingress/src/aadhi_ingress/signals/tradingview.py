"""Alerts from TradingView, put into the shape of a signal (record 0091).

TradingView sends the text of an alert to an address, and signs nothing. So the address holds
a secret, and the text is the one the platform wrote for the person to paste, with a few parts
that TradingView fills in. What was sent is never completed or corrected here: what does not
fit is refused, and the person reads why on their screen, because nobody reads the answer.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from aadhi_contracts import models
from pydantic import ValidationError

__all__ = ["REF", "alert_name", "fingerprint", "new_token", "read_alert", "symbol_of"]

REF: Final = "tradingview"
"""What stands for the one strategy of such a source."""
LIFETIME: Final = timedelta(hours=1)
_TIME: Final = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
_PLAIN: Final = re.compile(r"[\x20-\x7e]*")
_DELAYED: Final = re.compile(r"_(?:DL|DLY)$")

Refusal = tuple[str, str]
"""A reason code and the same in plain words."""


def new_token() -> str:
    return secrets.token_urlsafe(32)


def fingerprint(token: str) -> str:
    """All that is kept of a token. It has 256 random bits, so a plain hash cannot be undone."""
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def alert_name(raw: bytes) -> str:
    """One text is one alert: TradingView repeats it unchanged after a 5xx answer."""
    return hashlib.sha256(raw).hexdigest()


def symbol_of(exchange: str, ticker: str) -> str:
    """``NSE:RELIANCE``. Delayed prices are of the same instrument."""
    return f"{_DELAYED.sub('', exchange.upper())}:{ticker.upper()}"


def _stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _alert(raw: bytes) -> models.TradingViewAlert | Refusal:
    try:
        sent = json.loads(raw)
    except (ValueError, RecursionError):
        return "MESSAGE_NOT_READABLE", (
            "The message of the alert is not the text to paste from this page."
        )
    if isinstance(sent, dict):
        for value in sent.values():
            if isinstance(value, str) and "{{" in value:
                return "PLACEHOLDER_NOT_FILLED", (
                    "TradingView left a part in double braces as it was. Only an alert of a "
                    "strategy fills in the side: for any other alert, write buy or sell there."
                )
    try:
        alert = models.TradingViewAlert.model_validate(sent)
    except ValidationError as exc:
        # The names of our own fields are said back. What was sent instead is not.
        where = str((exc.errors()[0]["loc"] or ("message",))[0])
        known = where if where in models.TradingViewAlert.model_fields else "an extra field"
        return "MESSAGE_NOT_READABLE", (
            f"The message of the alert does not fit at: {known}. Paste the text from this page."
        )
    if not all(_PLAIN.fullmatch(str(value)) for value in alert.to_wire().values()):
        return "MESSAGE_NOT_READABLE", "The message of the alert has characters that do not belong."
    return alert


def read_alert(
    raw: bytes, *, source_id: str, account_id: str, instruments: list[dict[str, Any]], now: datetime
) -> tuple[dict[str, Any], Refusal | None]:
    """The alert in the shape of a signal, and why it goes no further if it does not."""
    name = alert_name(raw)
    message: dict[str, Any] = {
        "provider_id": source_id,
        "account_scope_ref": account_id,
        "strategy_ref": REF,
        "external_id": f"tv-{name[:16]}",
        "nonce": name,
        "instrument_id": "",
        "side": None,
        "parameters": {},
        "sent_at": _stamp(now),
        "expires_at": _stamp(now),
    }
    alert = _alert(raw)
    if isinstance(alert, tuple):
        return message, alert
    symbol = symbol_of(alert.exchange, alert.ticker)
    side = alert.side.strip().upper()
    message |= {
        "tradingview_symbol": symbol,
        "instrument_id": next(
            (i["instrument_id"] for i in instruments if i["tradingview_symbol"] == symbol), symbol
        ),
        "side": side if side in ("BUY", "SELL") else None,
        "parameters": {"quantity": alert.quantity},
    }
    try:
        if not _TIME.fullmatch(alert.sent_at):
            raise ValueError
        sent = datetime.fromisoformat(alert.sent_at).astimezone(UTC)
        message |= {"sent_at": _stamp(sent), "expires_at": _stamp(sent + LIFETIME)}
    except (ValueError, OverflowError):
        return message, ("TIME_NOT_VALID", "sent_at is not a time as TradingView writes it.")
    return message, None
