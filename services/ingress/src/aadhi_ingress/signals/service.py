"""Signed signals from outside become untrusted candidates, never orders (record 0067).

A person registers a *source*: a program outside the platform, the account it speaks for,
and the most it may ever say. A message of that source passes these gates in order:

1. **Who.** The signature must hold with a key that is in force. If not, the answer is 401,
   the same for every cause, and nothing is kept.
2. **Once.** The same message again has no further effect and gets its first receipt.
3. **When.** Sent within the last five minutes, not in the future, not expired.
4. **What.** The account, strategy, instrument and size that the source was registered with.
   The platform does not know what else the sender may mean, so it is never guessed.
5. **Assessment.** The opportunity rules (VORO) assess it like the signal of a strategy of
   the workspace. The forecast is worked out from that strategy's own tested trades. What
   the sender thinks of the trade is not asked and cannot be sent.

TradingView cannot sign. For a source of that kind the secret address it sends to takes the
place of gate 1, and the other gates are the same (record 0091).

What comes out is a candidate with a signed record, for a person to look at. There is no
path from here to an order: a person or a bot that wants one goes through the mandate, the
risk service and the order manager like always.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from aadhi_contracts import format_decimal, models, topics
from aadhi_sdk import idempotency, safety, signals
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from fastapi import Response
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from aadhi_ingress.signals import store, tradingview
from aadhi_ingress.signals.ports import Away, GatewayPorts, Refused
from aadhi_ingress.signals.store import Source, Stored

__all__ = ["CLOCK_SKEW", "MAX_AGE", "MAX_ALERT_BYTES", "MAX_BYTES", "MAX_LIFETIME", "SignalGateway"]

R = models.Role
PRODUCER: Final = "ingress"
VENUE: Final = "PAPER"
MODE: Final = models.ExecutionMode.PAPER
MAX_BYTES: Final = 8192
MAX_ALERT_BYTES: Final = 2048
CLOCK_SKEW: Final = timedelta(seconds=30)
MAX_AGE: Final = timedelta(minutes=5)
MAX_LIFETIME: Final = timedelta(hours=1)
ANSWER_WITHIN: Final = 2.0
"""Seconds. TradingView hangs up after three, the way there and back included."""
MAX_SOURCES: Final = 20
MAX_KEYS_IN_FORCE: Final = 3
TRADERS: Final = frozenset({R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TRADER_OPERATOR, R.TENANT_ADMIN})  # fmt: skip
OVERSEERS: Final = frozenset({R.RISK_OFFICER, R.COMPLIANCE_OFFICER, R.TENANT_ADMIN})
SIGNED: Final = models.SignalSourceKind.SIGNED_PROGRAM.value
TRADINGVIEW: Final = models.SignalSourceKind.TRADINGVIEW.value
_MOMENT: Final = TypeAdapter(AwareDatetime)
_log = logging.getLogger("aadhi.ingress.signals")
_TEXT: Final = re.compile(r"[\x21-\x7e]{1,128}")
_NUMBER: Final = re.compile(r"(0|[1-9][0-9]{0,17})(\.[0-9]{1,18})?")


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class _Verdict:
    """Why a message goes no further."""

    status: str
    code: str
    detail: str


def _rejected(code: str, detail: str) -> _Verdict:
    return _Verdict("REJECTED", code, detail)


def _quarantined(code: str, detail: str) -> _Verdict:
    return _Verdict("QUARANTINED", code, detail)


def _times(message: Mapping[str, Any]) -> tuple[datetime, datetime]:
    """When it was sent and when it expires."""
    return (
        _MOMENT.validate_python(message["sent_at"]),
        _MOMENT.validate_python(message["expires_at"]),
    )


Reader = Callable[[Source], tuple[dict[str, Any], _Verdict | None]]
"""Gives the message of a source, and a verdict if it cannot be read."""


def _quantity(text: str | None) -> Decimal | None:
    if text is None or not _NUMBER.fullmatch(text):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:  # pragma: no cover - the pattern allows only numbers
        return None
    return value if value > 0 else None


def read_message(raw: bytes) -> dict[str, Any]:
    """The message as it was sent. Its values stay exactly the text that was signed."""
    if len(raw) > MAX_BYTES:
        raise ApiError.validation("The message is larger than 8 KB.")
    try:
        message = json.loads(raw)
        models.SignalEnvelope.model_validate(message)
    except ValidationError as exc:
        where = ".".join(str(part) for part in exc.errors()[0]["loc"])
        raise ApiError.validation(f"The message does not fit the contract at: {where}.") from None
    except (ValueError, RecursionError):
        raise ApiError.validation("The message is not readable as JSON.") from None
    names = ("provider_id", "external_id", "nonce", "key_id", "strategy_ref", "account_scope_ref")
    for name in names:
        if not isinstance(message[name], str) or not _TEXT.fullmatch(message[name]):
            raise ApiError.validation(f"{name} is 1 to 128 plain characters without spaces.")
    texts = [v for k, v in message.items() if k != "parameters"]
    texts += list((message.get("parameters") or {}).values())
    if any(value is not None and not isinstance(value, str) for value in texts):
        raise ApiError.validation("Every value of a message is text.")
    return dict(message)


class SignalGateway:
    def __init__(
        self,
        database: Database | None,
        ports: GatewayPorts,
        *,
        clock: Callable[[], datetime] = _now,
        answer_within: float = ANSWER_WITHIN,
    ) -> None:
        self._database, self._ports, self._clock = database, ports, clock
        self._answer_within = answer_within
        self._going_on: set[asyncio.Task[dict[str, Any]]] = set()

    @property
    def _db(self) -> Database:
        if self._database is None:
            raise ApiError.dependency_unavailable("The signal store")
        return self._database

    # Sources ---------------------------------------------------------------------------------

    @staticmethod
    def _may_change(principal: Principal, account_id: str) -> None:
        if principal.actor_type != "USER" or not principal.has_any_role(TRADERS):
            raise ApiError.forbidden("Your role cannot set up a signal source.")
        if not principal.can_access_account(account_id):
            raise ApiError.forbidden("You do not have access to this account.")
        if not principal.mfa:
            raise ApiError.mfa_required()
        safety.assert_simulated_mode(MODE)

    @staticmethod
    def _may_see(principal: Principal, account_id: str) -> bool:
        return principal.has_any_role(OVERSEERS) or principal.can_access_account(account_id)

    async def _source(
        self, conn: Connection, principal: Principal, source_id: str, *, lock: bool = False
    ) -> Source:
        found = await store.source(conn, source_id, lock=lock)
        # Somebody who may not see it learns nothing, not even that it is there.
        if found is None or not self._may_see(principal, found.account_id):
            raise ApiError.not_found("Signal source")
        return found

    async def _shown(self, conn: Connection, source: Source) -> models.SignalSource:
        return source.shown((await store.keys(conn, [source.source_id]))[source.source_id])

    async def _audit(
        self, principal: Principal, done: str, source_id: str, after: dict[str, Any]
    ) -> None:
        """Recorded before it is committed. If the trail cannot take it, nothing changes."""
        await self._ports.audit(
            principal.tenant_id,
            models.AuditEventDraft.model_validate(
                {
                    "actor_id": principal.subject,
                    "actor_type": "USER",
                    "action": f"ingress.signal_source.{done}",
                    "resource_type": "signal_source",
                    "resource_id": source_id,
                    "correlation_id": new_id("audit"),
                    "after": after,
                }
            ),
        )

    @staticmethod
    def _name(text: str) -> str:
        name = text.strip()
        if not name or not name.isprintable():
            raise ApiError.validation("Give the source a name of ordinary characters.")
        return name

    async def _instruments(self, ids: list[str], authorization: str) -> list[dict[str, Any]]:
        """What the assessment needs to know of them, read with the person's own access."""
        if len(set(ids)) != len(ids):
            raise ApiError.validation("An instrument is listed twice.")
        instruments = []
        for instrument_id in ids:
            found = await self._ports.instrument(instrument_id, authorization)
            if found is None:
                raise ApiError.validation(f"Instrument {instrument_id} is not known.")
            instruments.append(
                {
                    "instrument_id": instrument_id,
                    "symbol": found.symbol,
                    "venue": found.venue,
                    "asset_class": found.asset_class.value,
                    "currency": found.quote_currency,
                }
            )
        return instruments

    @staticmethod
    async def _room_for_one(conn: Connection) -> None:
        in_force = [s for s in await store.sources(conn) if s.revoked_at is None]
        if len(in_force) >= MAX_SOURCES:
            raise ApiError.conflict(f"A workspace has at most {MAX_SOURCES} sources in force.")

    async def register(
        self, principal: Principal, body: models.SignalSourceCreate, *, key: str, authorization: str
    ) -> Response:
        self._may_change(principal, body.account_id)
        name = self._name(body.name)
        if body.max_quantity <= 0:
            raise ApiError.validation("max_quantity must be more than zero.")
        refs = [s.strategy_ref for s in body.strategies]
        if len(set(refs)) != len(refs):
            raise ApiError.validation("A strategy name is listed twice.")
        instruments = await self._instruments(body.instrument_ids, authorization)
        if signals.is_weak(body.public_key):
            raise ApiError.validation("This is not a usable public key. Make a new pair of keys.")
        now, tenant_id = self._clock(), principal.tenant_id
        source = Source(
            source_id=new_id("signal_source"),
            kind=SIGNED,
            account_id=body.account_id,
            name=name,
            scope={
                "strategies": [s.to_wire() for s in body.strategies],
                "instruments": instruments,
                "max_quantity": format_decimal(body.max_quantity),
                "max_per_minute": body.max_per_minute or 10,
            },
            created_by=principal.subject,
            created_at=now,
            revoked_at=None,
        )
        async with self._db.tenant(tenant_id) as conn:
            replay = await idempotency.begin(conn, tenant_id, key, "createSignalSource", body)
            if replay is not None:
                return replay.response()
            await self._room_for_one(conn)
            await store.add_source(conn, tenant_id, source)
            key_id = new_id("signal_key")
            await store.add_key(conn, tenant_id, source.source_id, key_id, body.public_key, now)
            shown = await self._shown(conn, source)
            await self._audit(
                principal, "created", source.source_id,
                {"name": name, "account_id": body.account_id, "key_id": key_id, **source.scope},
            )  # fmt: skip
            return await idempotency.complete(conn, tenant_id, key, 201, shown)

    async def register_tradingview(
        self,
        principal: Principal,
        body: models.TradingViewSourceCreate,
        *,
        key: str,
        authorization: str,
    ) -> Response:
        """A source that is known by a secret address. The secret leaves here once."""
        self._may_change(principal, body.account_id)
        name = self._name(body.name)
        if body.max_quantity <= 0:
            raise ApiError.validation("max_quantity must be more than zero.")
        symbols = [i.tradingview_symbol.upper() for i in body.instruments]
        if len(set(symbols)) != len(symbols):
            raise ApiError.validation("A TradingView symbol is listed twice.")
        found = await self._instruments([i.instrument_id for i in body.instruments], authorization)
        now, tenant_id = self._clock(), principal.tenant_id
        source = Source(
            source_id=new_id("signal_source"),
            kind=TRADINGVIEW,
            account_id=body.account_id,
            name=name,
            scope={
                "strategies": [
                    {
                        "strategy_ref": tradingview.REF,
                        "strategy_version_id": body.strategy_version_id,
                    }
                ],
                "instruments": [
                    {**instrument, "tradingview_symbol": symbol}
                    for instrument, symbol in zip(found, symbols, strict=True)
                ],
                "max_quantity": format_decimal(body.max_quantity),
                "max_per_minute": body.max_per_minute or 10,
            },
            created_by=principal.subject,
            created_at=now,
            revoked_at=None,
        )
        async with self._db.tenant(tenant_id) as conn:
            replay = await idempotency.begin(conn, tenant_id, key, "createTradingViewSource", body)
            if replay is not None:
                return replay.response()
            await self._room_for_one(conn)
            await store.add_source(conn, tenant_id, source)
            token = tradingview.new_token()
            await store.add_address(
                conn, tenant_id, source.source_id, tradingview.fingerprint(token), now
            )
            issued = models.TradingViewSourceIssued(
                source=await self._shown(conn, source), token=token
            )
            await self._audit(
                principal, "created", source.source_id,
                {"name": name, "account_id": body.account_id, "kind": source.kind, **source.scope},
            )  # fmt: skip
            # Shown once: a replay of this request does not show it again.
            await idempotency.complete(conn, tenant_id, key, 201, issued.to_wire() | {"token": ""})
        return Response(
            issued.model_dump_json(),
            status_code=201,
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    async def add_key(
        self, principal: Principal, source_id: str, body: models.SignalKeyCreate, *, key: str
    ) -> Response:
        if signals.is_weak(body.public_key):
            raise ApiError.validation("This is not a usable public key. Make a new pair of keys.")
        tenant_id, now = principal.tenant_id, self._clock()
        overlap = timedelta(hours=24 if body.overlap_hours is None else body.overlap_hours)
        async with self._db.tenant(tenant_id) as conn:
            source = await self._source(conn, principal, source_id, lock=True)
            self._may_change(principal, source.account_id)
            asked = {"source_id": source_id, **body.to_wire()}
            replay = await idempotency.begin(conn, tenant_id, key, "addSignalKey", asked)
            if replay is not None:
                return replay.response()
            if source.revoked_at is not None:
                raise ApiError.conflict("This source was revoked. Register a new one.")
            if source.kind != SIGNED:
                raise ApiError.conflict(
                    "TradingView has no key. Revoke the source and add another."
                )
            await store.end_keys(conn, source_id, now + overlap)
            held = (await store.keys(conn, [source_id]))[source_id]
            if sum(k["ends_at"] > now for k in held) >= MAX_KEYS_IN_FORCE:
                raise ApiError.conflict(
                    f"{MAX_KEYS_IN_FORCE} keys are still in force. Use an overlap of 0 hours to "
                    "end them now."
                )
            key_id = new_id("signal_key")
            await store.add_key(conn, tenant_id, source_id, key_id, body.public_key, now)
            shown = await self._shown(conn, source)
            await self._audit(
                principal, "key_added", source_id,
                {"key_id": key_id, "earlier_keys_end_at": _stamp(now + overlap)},
            )  # fmt: skip
            return await idempotency.complete(conn, tenant_id, key, 201, shown)

    async def revoke(self, principal: Principal, source_id: str, *, key: str) -> Response:
        """Whoever may see a source may end it. It only ever takes something away."""
        tenant_id = principal.tenant_id
        if principal.actor_type != "USER":
            raise ApiError.forbidden()
        async with self._db.tenant(tenant_id) as conn:
            source = await self._source(conn, principal, source_id, lock=True)
            replay = await idempotency.begin(conn, tenant_id, key, "revokeSignalSource", source_id)
            if replay is not None:
                return replay.response()
            if source.revoked_at is None:
                await store.revoke(conn, source_id, self._clock())
                source = await self._source(conn, principal, source_id)
                await self._audit(principal, "revoked", source_id, {"name": source.name})
            shown = await self._shown(conn, source)
            return await idempotency.complete(conn, tenant_id, key, 200, shown)

    async def list_sources(self, principal: Principal) -> models.SignalSourceList:
        async with self._db.tenant(principal.tenant_id) as conn:
            seen = [s for s in await store.sources(conn) if self._may_see(principal, s.account_id)]
            keys = await store.keys(conn, [s.source_id for s in seen])
        return models.SignalSourceList(items=[s.shown(keys[s.source_id]) for s in seen])

    async def list_signals(
        self, principal: Principal, source_id: str, limit: int
    ) -> models.SignalReceiptList:
        async with self._db.tenant(principal.tenant_id) as conn:
            await self._source(conn, principal, source_id)
            found = await store.newest(conn, source_id, limit)
        return models.SignalReceiptList(
            items=[models.SignalReceipt.model_validate(s.receipt) for s in found]
        )

    async def get(self, principal: Principal, signal_id: str) -> models.SignalReceipt:
        async with self._db.tenant(principal.tenant_id) as conn:
            found = await store.by_id(conn, signal_id)
            source = await store.source(conn, found.source_id) if found else None
        if found is None or source is None or not self._may_see(principal, source.account_id):
            raise ApiError.not_found("Signal")
        return models.SignalReceipt.model_validate(found.receipt)

    # Messages --------------------------------------------------------------------------------

    async def ingest(self, raw: bytes) -> dict[str, Any]:
        """One signed message, from anybody on the internet. Returns its receipt."""
        message = read_message(raw)
        key = await store.find_key(self._db, message["key_id"])
        now = self._clock()
        # The check runs also for an unknown key, so that the time taken says little.
        holds = signals.verify(message, key.public_key if key else "A" * 43 + "=")
        if key is None or not holds or (key.ends_at is not None and key.ends_at <= now):
            raise ApiError.unauthenticated("The signature was not accepted.")

        source, seen = await self._take(
            key.tenant_id, key.source_id, sha256_hex(message), lambda _: (message, None), now,
            refusal="The signature was not accepted.",
        )  # fmt: skip
        if seen.settled:
            return seen.receipt
        # Outside the transaction: another service answers in its own time. If it does not,
        # the message stays received and the sender's next try goes on from here.
        return await self._assess(key.tenant_id, source, seen)

    async def ingest_alert(self, token: str, raw: bytes) -> dict[str, Any]:
        """One alert of TradingView, sent to a secret address. Returns its receipt."""
        refusal, now = "The address was not accepted.", self._clock()
        address = await store.find_address(self._db, tradingview.fingerprint(token))
        if address is None:
            raise ApiError.unauthenticated(refusal)

        def read(source: Source) -> tuple[dict[str, Any], _Verdict | None]:
            message, refused = tradingview.read_alert(
                raw,
                source_id=source.source_id,
                account_id=source.account_id,
                instruments=source.scope["instruments"],
                now=now,
            )
            return message, _rejected(*refused) if refused else None

        source, seen = await self._take(
            address.tenant_id, address.source_id, tradingview.alert_name(raw), read, now,
            refusal=refusal,
        )  # fmt: skip
        if seen.settled:
            return seen.receipt
        # TradingView hangs up early and does not send again after that, but it does after a
        # 503. So it gets that in good time, and the assessment goes on without it.
        going_on = asyncio.create_task(self._assess(address.tenant_id, source, seen))
        self._going_on.add(going_on)
        going_on.add_done_callback(self._ended)
        done, _ = await asyncio.wait({going_on}, timeout=self._answer_within)
        if not done:
            raise self._not_yet()
        return going_on.result()

    def _ended(self, task: asyncio.Task[dict[str, Any]]) -> None:
        self._going_on.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _log.warning(
                "an alert was not assessed", extra={"fields": {"why": type(error).__name__}}
            )

    async def _take(
        self,
        tenant_id: str,
        source_id: str,
        name: str,
        read: Reader,
        now: datetime,
        *,
        refusal: str,
    ) -> tuple[Source, Stored]:
        """Receive a message once, whoever vouches for it. ``name`` is the hash that makes a
        repeat known. A settled result needs no assessment."""
        async with self._db.tenant(tenant_id) as conn:
            source = await store.source(conn, source_id, lock=True)
            if source is None or source.revoked_at is not None:
                raise ApiError.unauthenticated(refusal)
            seen = await store.by_hash(conn, source.source_id, name)
            if seen is not None and seen.settled:
                return source, replace(seen, receipt={**seen.receipt, "status": "DUPLICATE"})
            if seen is None:
                since = now - timedelta(minutes=1)
                per_minute = int(source.scope["max_per_minute"])
                if await store.received_since(conn, source.source_id, since) >= per_minute:
                    raise ApiError.rate_limited(60)
                message, verdict = read(source)
                seen = await self._receive(conn, tenant_id, source, message, name, now, verdict)
        return source, seen

    async def _receive(
        self,
        conn: Connection,
        tenant_id: str,
        source: Source,
        message: dict[str, Any],
        message_sha256: str,
        now: datetime,
        verdict: _Verdict | None,
    ) -> Stored:
        verdict = verdict or self._timely(message, now)
        if verdict is None:
            name_used, nonce_used = await store.used(
                conn, source.source_id, message["external_id"], message["nonce"]
            )
            if nonce_used:
                verdict = _rejected("NONCE_REUSED", "Another message had this nonce.")
            elif name_used:
                verdict = _rejected(
                    "EXTERNAL_ID_REUSED", "Another signal had this external_id. A change to a "
                    "signal is a new signal with a name of its own.",
                )  # fmt: skip
        verdict = verdict or self._in_scope(message, source)
        waiting = _quarantined(
            "BEING_ASSESSED",
            "The opportunity rules have not answered yet. The same message can be sent again.",
        )
        said = verdict or waiting
        receipt = {
            "signal_id": new_id("signal"),
            "status": said.status,
            "reason_code": said.code,
            "detail": said.detail,
            "candidate_id": None,
            "decision_id": None,
            "decision_code": None,
            "received_at": _stamp(now),
            "source_id": source.source_id,
            "external_id": message["external_id"],
            "strategy_ref": message["strategy_ref"],
            "instrument_id": message["instrument_id"],
            "side": message.get("side"),
            "quantity": (message.get("parameters") or {}).get("quantity"),
            "simulated": True,
        }
        stored = Stored(
            receipt["signal_id"], source.source_id, verdict is not None, message, receipt, now
        )
        await store.add(conn, tenant_id, stored, message_sha256, admitted=verdict is None)
        if verdict is not None:
            await self._announce(conn, tenant_id, receipt)
        return stored

    @staticmethod
    def _timely(message: dict[str, Any], now: datetime) -> _Verdict | None:
        sent, expires = _times(message)
        if sent > now + CLOCK_SKEW:
            return _rejected("SENT_IN_THE_FUTURE", "sent_at is later than the time here.")
        if expires <= sent or expires - sent > MAX_LIFETIME:
            return _rejected("LIFETIME_NOT_ALLOWED", "A signal lives for up to one hour.")
        if expires <= now:
            return _rejected("EXPIRED", "The signal had expired when it arrived.")
        if sent < now - MAX_AGE:
            return _rejected("STALE", "The signal was sent more than five minutes ago.")
        return None

    @staticmethod
    def _in_scope(message: dict[str, Any], source: Source) -> _Verdict | None:
        if message["provider_id"] != source.source_id:
            return _rejected("PROVIDER_MISMATCH", "The key belongs to another source.")
        if message["account_scope_ref"] != source.account_id:
            return _rejected("ACCOUNT_OUT_OF_SCOPE", "The source speaks for another account.")
        if source.strategy(message["strategy_ref"]) is None:
            return _quarantined(
                "STRATEGY_NOT_MAPPED", "The source is not set up for a strategy of this name."
            )
        if source.instrument(message["instrument_id"]) is None:
            named = message.get("tradingview_symbol") or "this instrument"
            return _quarantined("INSTRUMENT_NOT_MAPPED", f"The source is not set up for {named}.")
        parameters = message.get("parameters") or {}
        if message.get("desired_allocation") is not None or message.get("side") is None:
            return _rejected("SIDE_NEEDED", "A signal names a side and a quantity.")
        if set(parameters) - {"quantity"}:
            return _rejected("PARAMETER_NOT_ALLOWED", "The only parameter is quantity.")
        quantity = _quantity(parameters.get("quantity"))
        if quantity is None:
            return _rejected("QUANTITY_NOT_VALID", "quantity is a number above zero, as text.")
        if quantity > Decimal(source.scope["max_quantity"]):
            return _rejected(
                "QUANTITY_OUT_OF_SCOPE",
                f"The source may name at most {source.scope['max_quantity']}.",
            )
        return None

    async def _assess(self, tenant_id: str, source: Source, stored: Stored) -> dict[str, Any]:
        message = stored.message
        instrument = source.instrument(message["instrument_id"])
        strategy_version_id = source.strategy(message["strategy_ref"])
        assert instrument is not None and strategy_version_id is not None  # it was in scope
        sent, expires = _times(message)
        submission = models.SignalSubmission(
            account_id=source.account_id,
            strategy_version_id=strategy_version_id,
            instrument_id=message["instrument_id"],
            venue_id=VENUE,
            asset_class=instrument["asset_class"],
            side=message["side"],
            quantity=Decimal(message["parameters"]["quantity"]),
            currency=instrument["currency"],
            bar_time=min(sent, stored.received_at),
            expiry_time=expires,
            mode=MODE,
            signal_id=f"outside:{stored.signal_id}",
        )
        try:
            candidate = await self._ports.assess(
                tenant_id, submission, f"outside-{stored.signal_id}"
            )
        except Away:
            raise self._not_yet() from None
        except Refused as refused:
            outcome: dict[str, Any] = {
                "status": "REJECTED",
                "reason_code": refused.code,
                "detail": refused.detail,
            }
        else:
            outcome = {
                "status": "ACCEPTED_AS_CANDIDATE",
                "reason_code": None,
                "detail": None,
                "candidate_id": candidate["candidate_id"],
                "decision_id": candidate["decision_id"],
                "decision_code": candidate["decision_code"],
            }
        async with self._db.tenant(tenant_id) as conn:
            latest = await store.by_id(conn, stored.signal_id, lock=True)
            assert latest is not None
            if latest.settled:  # the same message arrived twice at once
                return {**latest.receipt, "status": "DUPLICATE"}
            receipt = {**latest.receipt, **outcome}
            await store.settle(conn, stored.signal_id, receipt)
            await self._announce(conn, tenant_id, receipt)
        return receipt

    @staticmethod
    def _not_yet() -> ApiError:
        return ApiError(
            models.ErrorCode.DEPENDENCY_UNAVAILABLE,
            503,
            "Temporarily unavailable",
            "The signal was received and could not be assessed yet. Send the same message again.",
            headers={"Retry-After": "5"},
        )

    @staticmethod
    async def _announce(conn: Connection, tenant_id: str, receipt: dict[str, Any]) -> None:
        accepted = receipt["status"] == "ACCEPTED_AS_CANDIDATE"
        await store.add_event(
            conn,
            new_event(
                topics.SIGNAL_INGESTED_V1 if accepted else topics.SIGNAL_REJECTED_V1,
                models.SignalReceipt.model_validate(receipt),
                producer=PRODUCER,
                tenant_id=tenant_id,
                correlation_id=receipt["decision_id"] or receipt["signal_id"],
                sequence=0,
                simulated=True,
            ),
        )
