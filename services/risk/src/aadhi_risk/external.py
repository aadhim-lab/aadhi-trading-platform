"""Trades placed outside the platform count in exposure (V3-01.12).

The import service publishes one ``import.trade/v1`` event for every trade of a confirmed
import. Risk takes them here and moves each into the position its limits are checked on,
exactly as it moves a fill of the order manager. Nothing here places, changes or cancels an
order anywhere: an imported trade is a fact about the past.

- A trade is applied once, by the ID of its event and by its trade ID.
- A trade that corrects an earlier one (``supersedes``) takes the earlier one out again.
- A trade whose instrument the data service does not know cannot be valued. It is kept as
  PARKED, and while an account has a parked trade the engine refuses new exposure in it:
  risk does not decide on a position it cannot see. Parked trades are tried again on every
  delivery and by ``retry_parked``.
- If the data service cannot be reached at all, the delivery fails and the sender retries.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.tokens import require_service, service_scope
from fastapi import APIRouter, Depends, FastAPI
from pydantic import ValidationError

from aadhi_risk import reconcile, shares
from aadhi_risk.context import Risk, RiskDep
from aadhi_risk.ports import Unavailable
from aadhi_risk.reservations import apply_fill, lock_account

__all__ = ["TOPIC", "attach_retry", "retry_parked", "router"]

router = APIRouter()
log = logging.getLogger("aadhi.risk.external")
TOPIC: Final = "import.trade/v1"
OWNER: Final = "ingress"
Sender = Annotated[Principal, Depends(require_service(OWNER, reconcile.OWNER, shares.OWNER))]
_OWNERS: Final = (
    {TOPIC: OWNER}
    | dict.fromkeys(reconcile.TOPICS, reconcile.OWNER)
    | dict.fromkeys(shares.TOPICS, shares.OWNER)
)

_UNKNOWN_INSTRUMENT: Final = "The data service does not know this instrument."
_OTHER_CURRENCY: Final = "The account already holds this instrument in another currency."


async def _terms(
    risk: Risk, tenant: str, instrument_ids: set[str]
) -> dict[str, models.Instrument | None]:
    """Instrument terms from the data service. Raises 503 when it cannot be asked."""
    if risk.market is None:
        raise ApiError.dependency_unavailable("The data service")
    found: dict[str, models.Instrument | None] = {}
    for instrument_id in sorted(instrument_ids):
        try:
            found[instrument_id] = await risk.market.instrument(tenant, instrument_id)
        except Unavailable as exc:
            raise ApiError.dependency_unavailable("The data service") from exc
    return found


async def _move(
    conn: Connection, tenant: str, trade: dict[str, Any], multiplier: Decimal, now: datetime, *,
    undo: bool = False, instrument: models.Instrument | None = None,
) -> None:  # fmt: skip
    """Put a trade into the position, or with ``undo`` take it out again. With the
    ``instrument``, the position also learns its venue and kind of market."""
    side = trade["side"]
    if undo:
        side = "SELL" if side == "BUY" else "BUY"
    await apply_fill(
        conn,
        {
            "tenant_id": tenant, "account_id": trade["account_id"],
            "instrument_id": trade["instrument_id"], "side": side,
            "currency": trade["currency"], "multiplier": multiplier, "mandate_id": None,
            "venue": instrument.venue if instrument else None,
            "asset_class": instrument.asset_class.value if instrument else None,
            "expiry": instrument.expiry if instrument else None,
            "underlying_instrument_id": instrument.underlying_instrument_id if instrument else None,
            "option_type": instrument.option_type.value if instrument and instrument.option_type else None,
            "strike": instrument.strike if instrument else None,
        },
        trade["quantity"], trade["price"], now,
    )  # fmt: skip


async def _count(
    conn: Connection, tenant: str, trade: dict[str, Any],
    terms: dict[str, models.Instrument | None], now: datetime,
) -> tuple[str, Decimal | None, str | None]:  # fmt: skip
    """Count a trade if it can be valued. Returns its status, multiplier and park reason."""
    instrument = terms.get(trade["instrument_id"])
    if instrument is None:
        return "PARKED", None, _UNKNOWN_INSTRUMENT
    held = await (
        await conn.execute(
            "SELECT currency FROM positions WHERE account_id = %s AND instrument_id = %s",
            [trade["account_id"], trade["instrument_id"]],
        )
    ).fetchone()
    if held is not None and held["currency"] != trade["currency"]:
        return "PARKED", None, _OTHER_CURRENCY
    multiplier = instrument.contract_multiplier if instrument.contract_multiplier is not None else Decimal(1)  # fmt: skip
    await _move(conn, tenant, trade, multiplier, now, instrument=instrument)
    return "COUNTED", multiplier, None


async def _retry_account(
    conn: Connection, tenant: str, account_id: str,
    terms: dict[str, models.Instrument | None], now: datetime,
) -> int:  # fmt: skip
    """Count the parked trades of an account that can be counted now. The caller holds the
    account's lock."""
    counted = 0
    parked = await (
        await conn.execute(
            "SELECT * FROM external_trades WHERE account_id = %s AND status = 'PARKED' "
            "ORDER BY executed_at, trade_id",
            [account_id],
        )
    ).fetchall()
    for trade in parked:
        status, multiplier, reason = await _count(conn, tenant, trade, terms, now)
        if status == "COUNTED":
            counted += 1
        await conn.execute(
            "UPDATE external_trades SET status = %s, multiplier = %s, park_reason = %s, "
            "updated_at = %s WHERE trade_id = %s",
            [status, multiplier, reason, now, trade["trade_id"]],
        )
    return counted


@router.post("/internal/v1/risk/events", response_model=models.RiskEventResult)
async def apply_risk_events(
    body: models.RiskEventBatch, principal: Sender, risk: RiskDep
) -> models.RiskEventResult:
    """The events of one service in a delivery, and only from the service that owns them."""
    tenant, now = principal.tenant_id, risk.clock()
    owner = _OWNERS.get(body.events[0].event_type)
    trades: list[tuple[str, models.ImportedTrade]] = []
    cases: list[tuple[str, models.ReconciliationCase]] = []
    actions: list[tuple[str, bool, models.CorporateAction]] = []
    for envelope in body.events:
        topic = envelope.event_type
        if owner is None or _OWNERS.get(topic) != owner:
            raise ApiError.validation(f"Risk does not take {topic} events here.")
        if envelope.producer != owner or service_scope(owner) not in principal.scopes:
            raise ApiError.forbidden(f"{topic} is delivered by the {owner} service.")
        if envelope.tenant_id != tenant:
            raise ApiError.forbidden("An event belongs to a different workspace.")
        if owner == shares.OWNER:
            actions.append(shares.parse(envelope))
            continue
        if owner == reconcile.OWNER:
            cases.append(reconcile.parse(envelope))
            continue
        try:
            trade = models.ImportedTrade.model_validate(envelope.payload)
        except ValidationError:
            raise ApiError.validation("An event does not carry an imported trade.") from None
        if trade.quantity <= 0 or trade.price.amount <= 0:
            raise ApiError.validation("An imported trade needs a quantity and a price above zero.")
        trades.append((envelope.event_id, trade))
    if actions:
        async with risk.db.tenant(tenant) as conn:
            changed, known, instruments = await shares.keep(conn, tenant, actions, now)
            holders = await (
                await conn.execute(
                    "SELECT DISTINCT account_id FROM positions WHERE instrument_id = ANY(%s) "
                    "ORDER BY account_id",
                    [sorted(instruments)],
                )
            ).fetchall()
            for holder in holders:  # the lock brings the positions across the action
                await lock_account(conn, tenant, holder["account_id"], now)
        return models.RiskEventResult(
            received=len(actions), applied=changed, duplicates=known, parked=0
        )
    if cases:
        async with risk.db.tenant(tenant) as conn:
            changed, known = await reconcile.apply(conn, tenant, cases, now)
        return models.RiskEventResult(
            received=len(cases), applied=changed, duplicates=known, parked=0
        )

    # Ask the data service before any lock is taken: a slow answer must not hold up decisions.
    async with risk.db.tenant(tenant) as conn:
        accounts = sorted({t.account_id for _, t in trades})
        waiting = await (
            await conn.execute(
                "SELECT DISTINCT instrument_id FROM external_trades "
                "WHERE account_id = ANY(%s) AND status = 'PARKED'",
                [accounts],
            )
        ).fetchall()
    wanted = {t.instrument_id for _, t in trades} | {r["instrument_id"] for r in waiting}
    terms = await _terms(risk, tenant, wanted)

    applied = duplicates = parked = 0
    async with risk.db.tenant(tenant) as conn:
        for account_id in accounts:
            await lock_account(conn, tenant, account_id, now)
        for event_id, trade in trades:
            seen = await (
                await conn.execute(
                    "SELECT status FROM external_trades WHERE trade_id = %s OR event_id = %s",
                    [trade.trade_id, event_id],
                )
            ).fetchone()
            if seen is not None:
                duplicates += 1  # delivered before, or corrected before it arrived
                continue
            if trade.supersedes is not None:
                await _take_out(conn, tenant, trade, now)
            row: dict[str, Any] = {
                "account_id": trade.account_id, "instrument_id": trade.instrument_id,
                "side": trade.side.value, "quantity": trade.quantity,
                "price": trade.price.amount, "currency": trade.price.currency,
            }  # fmt: skip
            status, multiplier, reason = await _count(conn, tenant, row, terms, now)
            await conn.execute(
                """
                INSERT INTO external_trades (tenant_id, trade_id, event_id, account_id,
                    instrument_id, side, quantity, price, currency, multiplier, executed_at,
                    supersedes, status, park_reason, received_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    tenant, trade.trade_id, event_id, trade.account_id, trade.instrument_id,
                    trade.side.value, trade.quantity, trade.price.amount, trade.price.currency,
                    multiplier, trade.executed_at, trade.supersedes, status, reason, now, now,
                ],
            )  # fmt: skip
            if status == "COUNTED":
                applied += 1
            else:
                parked += 1
                log.warning("imported trade parked", extra={"fields": {"trade_id": trade.trade_id, "reason": reason}})  # fmt: skip
        for account_id in accounts:
            applied += await _retry_account(conn, tenant, account_id, terms, now)
            # A trade from before a split is counted in the shares of its own day.
            await shares.restate(conn, account_id, now)
    return models.RiskEventResult(
        received=len(trades), applied=applied, duplicates=duplicates, parked=parked
    )


async def _take_out(
    conn: Connection, tenant: str, trade: models.ImportedTrade, now: datetime
) -> None:
    """The earlier trade that ``trade`` corrects no longer counts."""
    earlier = await (
        await conn.execute(
            "SELECT * FROM external_trades WHERE trade_id = %s FOR UPDATE", [trade.supersedes]
        )
    ).fetchone()
    if earlier is None:
        # Not here yet. Remember that it is void, so that it changes nothing if it arrives.
        await conn.execute(
            "INSERT INTO external_trades (tenant_id, trade_id, account_id, status, received_at, "
            "updated_at) VALUES (%s, %s, %s, 'VOID', %s, %s)",
            [tenant, trade.supersedes, trade.account_id, now, now],
        )
        return
    if earlier["account_id"] != trade.account_id:
        raise ApiError.validation("A correction names a trade of another account.")
    if earlier["status"] == "COUNTED":
        await _move(conn, tenant, earlier, earlier["multiplier"], now, undo=True)
        status = "REVERSED"
    elif earlier["status"] == "PARKED":
        status = "VOID"
    else:
        return
    await conn.execute(
        "UPDATE external_trades SET status = %s, park_reason = NULL, updated_at = %s "
        "WHERE trade_id = %s",
        [status, now, earlier["trade_id"]],
    )


async def retry_parked(risk: Risk) -> int:
    """Try every parked trade again. Returns how many are counted now."""
    if risk.database is None or risk.market is None:
        return 0
    async with risk.db.no_tenant() as conn:
        await conn.execute("SELECT set_config('app.risk_parked', 'on', true)")
        rows = await (
            await conn.execute(
                "SELECT DISTINCT tenant_id, account_id, instrument_id FROM external_trades "
                "WHERE status = 'PARKED' ORDER BY tenant_id, account_id LIMIT 500"
            )
        ).fetchall()
    counted = 0
    by_account: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        by_account.setdefault((row["tenant_id"], row["account_id"]), set()).add(row["instrument_id"])  # fmt: skip
    for (tenant, account_id), instruments in by_account.items():
        try:
            terms = await _terms(risk, tenant, instruments)
        except ApiError:
            continue  # the data service is away; the next round asks again
        async with risk.db.tenant(tenant) as conn:
            now = risk.clock()
            await lock_account(conn, tenant, account_id, now)
            counted += await _retry_account(conn, tenant, account_id, terms, now)
            await shares.restate(conn, account_id, now)
    return counted


def attach_retry(app: FastAPI, risk: Risk, *, interval_seconds: float = 60.0) -> None:
    tasks: list[asyncio.Task[None]] = []

    async def run() -> None:
        while True:
            try:
                await retry_parked(risk)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("retry of parked trades failed")
            await asyncio.sleep(interval_seconds)

    async def start() -> None:
        tasks.append(asyncio.create_task(run()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
