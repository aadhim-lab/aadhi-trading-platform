"""The ledger: books trades, and answers what an account holds and what it has made or lost.

**Booking.** Trades arrive as events (`import.trade/v1` from the import service,
`trade.fill/v1` from the order manager). Each event is applied at most once. A trade is
stored as a fact and never changed; what it posts is decided by replaying every trade of
its instrument in the order they happened (``book.replay``). So a trade that arrives late
(an older tradebook uploaded after a newer one) or a correction changes the booking of the
trades after it. The ledger then reverses exactly the posting groups that are no longer
right and posts the new ones. Nothing is edited; the history of what was believed stays.

**An event that cannot be booked** (unknown instrument, wrong currency, a correction of a
trade the ledger has never seen) is kept, opens a reconciliation case and announces
`reconcile.exception/v1`. The account then reports ``EXCEPTION`` until the event is
delivered again and can be booked. It is never dropped and never guessed at.

**Reading.** Positions and totals come from the read model written at booking time; market
values come from the data service at the moment of asking. A figure that cannot be
computed is absent with its reason, and the totals say they are incomplete.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event, parse_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, divide
from pydantic import ValidationError

from aadhi_ledger import book, reports
from aadhi_ledger.ports import InstrumentTerms, Market, Price
from aadhi_ledger.store import (
    AccountRecord,
    BookingRef,
    InboxRow,
    LedgerStore,
    LotRecord,
    PositionRecord,
    ReportRecord,
    TradeRecord,
    Tx,
)

__all__ = ["READER_SCOPES", "LedgerService"]

PRODUCER: Final = "ledger"
DEFAULT_BASE_CURRENCY: Final = "INR"
READER_SCOPES: Final = frozenset({"service:risk", "service:tca"})
"""Services that may read an account's portfolio and positions. They change nothing."""
_SOURCES: Final = {
    topics.IMPORT_TRADE_V1.name: "ingress",
    "import.applied/v1": "ingress",
    topics.TRADE_FILL_V1.name: "oms",
    topics.ACCOUNT_OPENED_V1.name: "control",
}
_CONFIDENCE_ORDER: Final = ("SYNTHETIC", "USER_IMPORTED", "SOURCE_ATTESTED", "VENUE_REPORTED", "RECONCILED")  # fmt: skip
_ZERO: Final = Decimal(0)
_MEDIA: Final = {"CSV": "text/csv; charset=utf-8", "JSON": "application/json"}
Absent = models.AbsenceReason


def _money(amount: Decimal, currency: str) -> models.Money:
    return models.Money(amount=amount, currency=currency)


def _weakest(values: Sequence[models.SourceConfidence]) -> models.SourceConfidence:
    return min(values, key=lambda v: _CONFIDENCE_ORDER.index(v.value))


def _to_trade(record: TradeRecord) -> book.Trade:
    return book.Trade(
        trade_id=record.trade_id,
        instrument_id=record.instrument_id,
        side=book.Side(record.side.value),
        quantity=record.quantity,
        price=record.price,
        currency=record.currency,
        multiplier=record.multiplier,
        executed_at=record.executed_at,
        funding=book.Funding.BROKER
        if record.source_type == "IMPORTED_TRADE"
        else book.Funding.CASH,
        ordinal=record.ordinal,
        fees=tuple((name, amount) for name, amount in record.fees),
        supersedes=record.supersedes,
    )


@dataclass(slots=True)
class _Incoming:
    envelope: models.EventEnvelope
    account_id: str
    trade: TradeRecord | None = None
    park: str | None = None
    opened: models.AccountOpened | None = None
    retry: bool = False
    """Parked earlier and tried again now. If it still cannot be booked nothing new is
    recorded: its case is already open."""


class LedgerService:
    def __init__(
        self,
        store: LedgerStore,
        market: Market,
        *,
        cost_basis: book.CostBasis = book.CostBasis.FIFO,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        report_lifetime: timedelta = timedelta(hours=24),
    ) -> None:
        self._store = store
        self._market = market
        self._cost_basis = cost_basis
        self._clock = clock
        self._report_lifetime = report_lifetime

    # -- who may do what ----------------------------------------------------------------

    @staticmethod
    def _may_read(principal: Principal, account_id: str) -> None:
        """A person reads the accounts in their token. The risk and cost-analysis services
        read any account of the tenant in their token. Anyone else is told it does not
        exist, so an account ID cannot be probed."""
        if principal.actor_type == "SERVICE":
            if principal.scopes.isdisjoint(READER_SCOPES):
                raise ApiError.forbidden()
            return
        if not principal.can_access_account(account_id):
            raise ApiError.not_found("Account")

    # -- booking ------------------------------------------------------------------------

    async def apply_events(
        self, principal: Principal, batch: models.LedgerEventBatch, *, authorization: str
    ) -> models.LedgerEventResult:
        if principal.actor_type != "SERVICE":
            raise ApiError.forbidden("Only a platform service delivers events.")
        incoming: list[_Incoming] = []
        payloads: list[ContractModel] = []
        for envelope in batch.events:
            owner = _SOURCES.get(envelope.event_type)
            if owner is None:
                raise ApiError.validation(f"The ledger does not take {envelope.event_type} events.")
            if f"service:{owner}" not in principal.scopes or envelope.producer != owner:
                raise ApiError.forbidden(
                    f"{envelope.event_type} is delivered by the {owner} service."
                )
            if envelope.tenant_id != principal.tenant_id:
                raise ApiError.forbidden("An event belongs to a different workspace.")
            try:
                _, payload = parse_event(envelope.to_wire())
            except (ValueError, ValidationError):
                raise ApiError.validation(
                    f"Event {envelope.event_id} does not match its schema."
                ) from None
            payloads.append(payload)
            incoming.append(_Incoming(envelope, str(getattr(payload, "account_id", ""))))

        # Events parked earlier are tried again with every delivery for their account: the
        # relay delivers an event once, so nothing else would bring them back.
        delivered = {item.envelope.event_id for item in incoming}
        async with self._store.transaction(principal.tenant_id) as tx:
            parked_rows = await tx.parked(sorted({item.account_id for item in incoming}))
        for position, row in enumerate(r for r in parked_rows if r.event_id not in delivered):
            try:
                envelope, payload = parse_event(row.envelope)
            except (ValueError, ValidationError):
                continue
            payloads.insert(position, payload)
            incoming.insert(position, _Incoming(envelope, row.account_id, retry=True))

        wanted = {
            p.instrument_id for p in payloads if isinstance(p, models.ImportedTrade | models.Fill)
        }
        # Asked before the transaction: a slow lookup must not hold database locks.
        terms = await self._market.terms(wanted, authorization=authorization) if wanted else {}
        now = self._clock()
        for item, payload in zip(incoming, payloads, strict=True):
            if isinstance(payload, models.ImportedTrade):
                item.trade, item.park = self._from_import(item.envelope, payload, terms, now)
            elif isinstance(payload, models.Fill):
                item.trade, item.park = self._from_fill(item.envelope, payload, terms, now)
            elif isinstance(payload, models.AccountOpened):
                item.opened = payload

        applied = duplicates = parked = groups_written = 0
        by_account: dict[str, list[_Incoming]] = {}
        for item in incoming:
            by_account.setdefault(item.account_id, []).append(item)
        async with self._store.transaction(principal.tenant_id) as tx:
            for account_id in sorted(by_account):
                await tx.lock_account(account_id)
                a, d, p, g = await self._apply_account(
                    tx, principal.tenant_id, account_id, by_account[account_id], now
                )
                applied, duplicates, parked, groups_written = applied + a, duplicates + d, parked + p, groups_written + g  # fmt: skip
        return models.LedgerEventResult(
            received=len(batch.events), applied=applied, duplicates=duplicates, parked=parked,
            posting_groups=groups_written,
        )  # fmt: skip

    @staticmethod
    def _check_terms(
        instrument_id: str, currency: str, quantity: Decimal, price: Decimal,
        terms: dict[str, InstrumentTerms],
    ) -> str | None:  # fmt: skip
        found = terms.get(instrument_id)
        if found is None:
            return f"Instrument {instrument_id} is not in the instrument list."
        if found.currency != currency:
            return f"The trade is priced in {currency} but {found.symbol} is quoted in {found.currency}."
        if quantity <= 0 or price < 0:
            return "The trade has a quantity or price that cannot be booked."
        return None

    def _from_import(
        self, envelope: models.EventEnvelope, t: models.ImportedTrade,
        terms: dict[str, InstrumentTerms], now: datetime,
    ) -> tuple[TradeRecord | None, str | None]:  # fmt: skip
        problem = self._check_terms(
            t.instrument_id, t.price.currency, t.quantity, t.price.amount, terms
        )
        if problem:
            return None, problem
        return TradeRecord(
            trade_id=t.trade_id, account_id=t.account_id, instrument_id=t.instrument_id,
            side=t.side, quantity=t.quantity, price=t.price.amount, currency=t.price.currency,
            multiplier=terms[t.instrument_id].multiplier, executed_at=t.executed_at,
            source_type="IMPORTED_TRADE", source_event_id=envelope.event_id,
            source_confidence=t.source_confidence, simulated=envelope.simulated,
            ordinal=t.source_row, supersedes=t.supersedes, broker_trade_id=t.broker_trade_id,
            broker_order_id=t.broker_order_id, import_id=t.import_id, recorded_at=now,
        ), None  # fmt: skip

    def _from_fill(
        self, envelope: models.EventEnvelope, f: models.Fill,
        terms: dict[str, InstrumentTerms], now: datetime,
    ) -> tuple[TradeRecord | None, str | None]:  # fmt: skip
        problem = self._check_terms(
            f.instrument_id, f.price.currency, f.quantity, f.price.amount, terms
        )
        if problem:
            return None, problem
        fees = [
            (name, amount)
            for name in book.FEE_COMPONENTS
            if (amount := getattr(f.fees, name, None)) is not None and amount != 0
        ]
        if fees and f.fees.currency != f.price.currency:
            return None, f"Fees are in {f.fees.currency} but the fill is in {f.price.currency}; no conversion rate was recorded."  # fmt: skip
        confidence = models.SourceConfidence.SYNTHETIC if f.simulated else models.SourceConfidence.VENUE_REPORTED  # fmt: skip
        return TradeRecord(
            trade_id=f.fill_id, account_id=f.account_id, instrument_id=f.instrument_id,
            side=f.side, quantity=f.quantity, price=f.price.amount, currency=f.price.currency,
            multiplier=terms[f.instrument_id].multiplier, executed_at=f.executed_at,
            source_type="FILL", source_event_id=envelope.event_id, source_confidence=confidence,
            simulated=f.simulated, fees=fees, order_id=f.order_id, venue=f.venue,
            natural_key=f"{f.venue}|{f.account_id}|{f.venue_execution_id}", recorded_at=now,
        ), None  # fmt: skip

    async def _apply_account(
        self, tx: Tx, tenant_id: str, account_id: str, items: list[_Incoming], now: datetime
    ) -> tuple[int, int, int, int]:
        done = await tx.inbox_known([i.envelope.event_id for i in items])
        candidates = [i.trade for i in items if i.trade is not None]
        known_ids, known_keys = await tx.known_trades(
            account_id,
            [t.trade_id for t in candidates] + [t.supersedes for t in candidates if t.supersedes],
            [t.natural_key for t in candidates if t.natural_key],
        )
        applied = duplicates = parked = 0
        inbox: list[InboxRow] = []
        fresh: list[TradeRecord] = []
        announcements: list[tuple[topics.Topic, ContractModel, models.EventEnvelope]] = []
        affected: set[str] = set()
        batch_instruments: dict[str, str] = {}
        newly: set[str] = set()

        def remember(item: _Incoming, status: str, reason: str | None = None) -> None:
            done.add(item.envelope.event_id)
            inbox.append(
                InboxRow(
                    event_id=item.envelope.event_id, event_type=item.envelope.event_type,
                    account_id=account_id, status=status, reason=reason,
                    envelope=item.envelope.to_wire(), received_at=now,
                )
            )  # fmt: skip

        for item in items:
            trade = item.trade
            if item.envelope.event_id in done:
                duplicates += 1
                continue
            if trade is not None and item.park is None:
                if trade.trade_id in known_ids or trade.trade_id in batch_instruments or (
                    trade.natural_key is not None and trade.natural_key in known_keys
                ):  # fmt: skip
                    duplicates += 1
                    remember(item, "IGNORED", "This trade is already recorded.")
                    continue
                if trade.supersedes:
                    old = known_ids.get(trade.supersedes) or batch_instruments.get(trade.supersedes)
                    if old is None:
                        item.park = f"It corrects trade {trade.supersedes}, which the ledger has not received."  # fmt: skip
                    elif old != trade.instrument_id:
                        item.park = f"It corrects trade {trade.supersedes}, which is in a different instrument."  # fmt: skip
            if item.park is not None and item.retry:
                continue
            if item.park is not None:
                parked += 1
                remember(item, "PARKED", item.park)
                case = models.ReconciliationCase.model_validate(
                    {
                        "case_id": new_id("reconciliation_case"), "account_id": account_id,
                        "kind": "UNKNOWN_FILL", "status": "OPEN", "detail": item.park,
                        "source_event_id": item.envelope.event_id, "opened_at": now,
                    }
                )  # fmt: skip
                await tx.add_case(case)
                announcements.append((topics.RECONCILE_EXCEPTION_V1, case, item.envelope))
                continue
            applied += 1
            newly.add(item.envelope.event_id)
            remember(item, "APPLIED")
            await tx.resolve_cases(item.envelope.event_id)
            if trade is not None:
                fresh.append(trade)
                batch_instruments[trade.trade_id] = trade.instrument_id
                if trade.natural_key:
                    known_keys.add(trade.natural_key)
                affected.add(trade.instrument_id)

        await tx.inbox_add(inbox)
        account = await tx.get_account(account_id)
        groups: list[models.PostingGroup] = []
        for opened in [
            i.opened for i in items if i.opened is not None and i.envelope.event_id in newly
        ]:
            account, funding = self._open_account(account, opened, now)
            await tx.put_account(account)
            groups += funding
        if fresh and account is None:
            account = AccountRecord(
                account_id=account_id, base_currency=fresh[0].currency,
                cost_basis_method=self._cost_basis.value, opened_at=now,
            )  # fmt: skip
            await tx.put_account(account)
        await tx.insert_trades(fresh)
        if account is not None:
            for instrument_id in sorted(affected):
                groups += await self._rebook(tx, account, instrument_id, now)
        await tx.insert_groups(groups)

        first = await tx.reserve_sequences(account_id, len(groups) + len(announcements))
        events = [
            new_event(
                topics.LEDGER_POSTED_V1,
                group,
                producer=PRODUCER,
                tenant_id=tenant_id,
                correlation_id=group.posting_group_id,
                sequence=first + n,
                event_time=now,
            )
            for n, group in enumerate(groups)
        ]
        events += [
            new_event(
                topic,
                payload,
                producer=PRODUCER,
                tenant_id=tenant_id,
                correlation_id=cause.correlation_id,
                causation_id=cause.event_id,
                sequence=first + len(groups) + n,
                event_time=now,
                simulated=cause.simulated,
            )
            for n, (topic, payload, cause) in enumerate(announcements)
        ]
        await tx.add_events(events)
        return applied, duplicates, parked, len(groups)

    def _open_account(
        self, account: AccountRecord | None, opened: models.AccountOpened, now: datetime
    ) -> tuple[AccountRecord, list[models.PostingGroup]]:
        """Record what the control service says about the account. A paper account's
        simulated opening balance is booked as its first posting: cash against opening
        equity. Real money never enters this way; an imported account has no balance here."""
        if account is None:
            account = AccountRecord(
                account_id=opened.account_id, base_currency=opened.base_currency,
                cost_basis_method=self._cost_basis.value, opened_at=opened.opened_at,
                kind=opened.kind.value,
            )  # fmt: skip
        else:
            account = account.model_copy(update={"kind": opened.kind.value})
        cash = opened.starting_cash
        if cash is None or cash.amount <= 0 or opened.kind.value != "PAPER" or not opened.simulated:
            return account, []
        group_id = new_id("posting_group")
        entries = [
            models.LedgerEntry.model_validate(
                {
                    "entry_id": new_id("entry"),
                    "posting_group_id": group_id,
                    "account_id": opened.account_id,
                    "ledger_account": f"{name}:{cash.currency}",
                    "direction": direction,
                    "amount": cash,
                    "posted_at": now,
                    "effective_at": opened.opened_at,
                    "source_type": "DEPOSIT",
                    "source_id": opened.account_id,
                    "simulated": True,
                }
            )
            for name, direction in (("cash", "DEBIT"), ("opening_equity", "CREDIT"))
        ]
        group = models.PostingGroup(
            posting_group_id=group_id, account_id=opened.account_id, entries=entries,
            posted_at=now, reason="Simulated opening balance of a paper account.", simulated=True,
        )  # fmt: skip
        return account, [group]

    async def _rebook(
        self, tx: Tx, account: AccountRecord, instrument_id: str, now: datetime
    ) -> list[models.PostingGroup]:
        """Bring the postings of one instrument in line with its trades."""
        records = await tx.trades(account.account_id, instrument_id)
        by_id = {r.trade_id: r for r in records}
        superseded_by = {r.supersedes: r.trade_id for r in records if r.supersedes}
        result = book.replay(
            [_to_trade(r) for r in records], book.CostBasis(account.cost_basis_method)
        )
        current = await tx.bookings(account.account_id, instrument_id)
        wanted = {b.trade_id: b for b in result.bookings}
        groups: list[models.PostingGroup] = []

        for trade_id, ref in current.items():
            booking = wanted.get(trade_id)
            if booking is not None and booking.digest == ref.digest:
                continue
            record = by_id[trade_id]
            reason = (
                f"Trade {trade_id} was corrected by {superseded_by[trade_id]}."
                if trade_id in superseded_by
                else "An earlier trade was added or corrected, which changes what this trade closes."
            )
            old = await tx.group_entries(ref.posting_group_id)
            group_id = new_id("posting_group")
            entries = [
                models.LedgerEntry.model_validate(
                    {
                        "entry_id": new_id("entry"),
                        "posting_group_id": group_id,
                        "account_id": account.account_id,
                        "ledger_account": e.ledger_account,
                        "direction": "CREDIT" if e.direction.value == "DEBIT" else "DEBIT",
                        "amount": e.amount,
                        "posted_at": now,
                        "effective_at": e.effective_at,
                        "instrument_id": instrument_id,
                        "source_type": "CORRECTION",
                        "source_id": trade_id,
                        "reverses_entry_id": e.entry_id,
                        "simulated": e.simulated,
                    }
                )
                for e in old
            ]
            groups.append(
                models.PostingGroup(
                    posting_group_id=group_id, account_id=account.account_id, entries=entries,
                    posted_at=now, reason=reason, reverses_posting_group_id=ref.posting_group_id,
                    simulated=record.simulated,
                )
            )  # fmt: skip
            await tx.set_booking(account.account_id, instrument_id, trade_id, None)

        for booking in result.bookings:
            ref_now = current.get(booking.trade_id)
            if (ref_now is not None and ref_now.digest == booking.digest) or not booking.lines:
                continue
            record = by_id[booking.trade_id]
            group_id = new_id("posting_group")
            entries = [
                models.LedgerEntry.model_validate(
                    {
                        "entry_id": new_id("entry"),
                        "posting_group_id": group_id,
                        "account_id": account.account_id,
                        "ledger_account": line.ledger_account,
                        "direction": line.direction.value,
                        "amount": _money(line.amount, line.currency),
                        "posted_at": now,
                        "effective_at": record.executed_at,
                        "instrument_id": instrument_id,
                        "source_type": "FEE"
                        if line.ledger_account.startswith("fees:")
                        else record.source_type,
                        "source_id": record.trade_id,
                        "simulated": record.simulated,
                    }
                )
                for line in booking.lines
            ]
            groups.append(
                models.PostingGroup(
                    posting_group_id=group_id, account_id=account.account_id, entries=entries,
                    posted_at=now, simulated=record.simulated,
                    reason="Booked again after a correction." if ref_now is not None else None,
                )
            )  # fmt: skip
            await tx.set_booking(
                account.account_id, instrument_id, booking.trade_id,
                BookingRef(group_id, booking.digest),
            )  # fmt: skip

        effective = [
            by_id[t.trade_id] for t in book.effective_trades(_to_trade(r) for r in records)
        ]
        await tx.put_position(
            PositionRecord(
                account_id=account.account_id, instrument_id=instrument_id,
                currency=effective[0].currency, multiplier=effective[-1].multiplier,
                quantity=result.quantity, cost_basis=result.cost_basis,
                average_cost=divide(
                    result.cost_basis, abs(result.quantity) * effective[-1].multiplier,
                    book.AVERAGE_COST_PLACES, Rounding.HALF_EVEN,
                ).normalize() if result.quantity != 0 else _ZERO,
                realized_pnl=result.realized_pnl, fees=result.fees,
                lots=[
                    LotRecord(trade_id=lot.trade_id, opened_at=lot.opened_at,
                              quantity=lot.quantity, cost=lot.cost)
                    for lot in result.lots
                ],
                trade_count=len(effective),
                source_confidence=_weakest([r.source_confidence for r in effective]),
                simulated=any(r.simulated for r in effective),
                imported_only=all(r.source_type == "IMPORTED_TRADE" for r in effective),
                last_trade_at=max(r.executed_at for r in effective), updated_at=now,
            )
        )  # fmt: skip
        return groups

    # -- reading ------------------------------------------------------------------------

    def _position(
        self, record: PositionRecord, price: Price | None, now: datetime
    ) -> models.Position:
        cur = record.currency
        data: dict[str, Any] = {
            "account_id": record.account_id, "instrument_id": record.instrument_id,
            "quantity": record.quantity, "average_cost": _money(record.average_cost, cur),
            "realized_pnl": _money(record.realized_pnl, cur),
            "cost_basis": _money(record.cost_basis, cur),
            "contract_multiplier": record.multiplier, "fees_paid": _money(record.fees, cur),
            "source_confidence": record.source_confidence, "as_of": now,
            "simulated": record.simulated, "price_stale": False, "notes": [], "absences": [],
        }  # fmt: skip
        if record.quantity < 0 and record.imported_only:
            data["notes"].append("SOLD_MORE_THAN_BOUGHT")
        if record.quantity == 0:
            return models.Position.model_validate(data)
        reason: models.AbsenceReason | None = None
        if price is None:
            reason = Absent.NOT_YET_AVAILABLE
        elif price.price is None:
            reason = price.absence or Absent.NOT_YET_AVAILABLE
        elif price.currency != cur:
            reason = Absent.NOT_YET_AVAILABLE  # needs a conversion rate
        if reason is not None or price is None or price.price is None:
            data["absences"] = [
                {"field": name, "reason": reason}
                for name in ("market_price", "market_value", "unrealized_pnl")
            ]
            return models.Position.model_validate(data)
        value, unrealized = book.unrealized_pnl(
            record.quantity, record.cost_basis, price.price, record.multiplier
        )
        data |= {
            "market_price": _money(price.price, cur), "market_value": _money(value, cur),
            "unrealized_pnl": _money(unrealized, cur), "price_stale": price.stale,
            "price_as_of": price.as_of, "simulated": record.simulated or price.synthetic,
        }  # fmt: skip
        return models.Position.model_validate(data)

    async def _priced(
        self, records: Sequence[PositionRecord], authorization: str
    ) -> list[models.Position]:
        open_ids = {r.instrument_id for r in records if r.quantity != 0}
        prices = (
            await self._market.prices(open_ids, authorization=authorization) if open_ids else {}
        )
        now = self._clock()
        return [self._position(r, prices.get(r.instrument_id), now) for r in records]

    async def positions(
        self, principal: Principal, account_id: str, *, cursor: str | None, limit: int,
        include_closed: bool, authorization: str,
    ) -> models.PositionPage:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await tx.positions(account_id)
        chosen = [
            r for r in records
            if (include_closed or r.quantity != 0) and (cursor is None or r.instrument_id > cursor)
        ]  # fmt: skip
        page = chosen[:limit]
        return models.PositionPage(
            items=await self._priced(page, authorization),
            next_cursor=page[-1].instrument_id if len(chosen) > limit else None,
        )

    async def portfolio(
        self, principal: Principal, account_id: str, *, authorization: str
    ) -> models.Portfolio:
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            account = await tx.get_account(account_id)
            records = await tx.positions(account_id)
            cases = await tx.open_cases(account_id)
            balances = await tx.balances(account_id)
        base = account.base_currency if account else DEFAULT_BASE_CURRENCY
        positions = await self._priced(records, authorization)
        absences: dict[str, models.AbsenceReason] = {}
        value = unrealized = gross = cost = realized = fees = _ZERO
        valued = 0
        oldest: datetime | None = None
        open_count = 0
        with book.exact():
            for record, position in zip(records, positions, strict=True):
                if record.currency != base:
                    # No conversion rates are recorded yet, so another currency is left out
                    # of the totals and named, not converted at a guessed rate.
                    absences[f"fx:{record.currency}"] = Absent.NOT_YET_AVAILABLE
                    continue
                realized += record.realized_pnl
                fees += record.fees
                if record.quantity == 0:
                    continue
                open_count += 1
                cost += record.cost_basis
                if position.market_value is None or position.unrealized_pnl is None:
                    reason = (
                        position.absences[0].reason
                        if position.absences
                        else Absent.NOT_YET_AVAILABLE
                    )
                    absences.setdefault(f"market_value:{record.instrument_id}", reason)
                    continue
                valued += 1
                value += position.market_value.amount
                gross += abs(position.market_value.amount)
                unrealized += position.unrealized_pnl.amount
                if position.price_as_of and (oldest is None or position.price_as_of < oldest):
                    oldest = position.price_as_of
            cash = {
                name.split(":", 1)[1]: amount
                for name, amount in sorted(balances.items())
                if name.startswith("cash:")
            }
            for currency in cash:
                if currency != base:
                    absences[f"fx:{currency}"] = Absent.NOT_YET_AVAILABLE
            equity = cash.get(base, _ZERO) + value
            net = realized + unrealized - fees
        complete = not absences
        if not complete:
            worst = Absent.NOT_LICENSED if Absent.NOT_LICENSED in absences.values() else Absent.NOT_YET_AVAILABLE  # fmt: skip
            for name in ("equity", "unrealized_pnl", "gross_exposure", "net_exposure", "net_pnl"):
                absences[name] = worst
        kind = account.kind if account else None
        paper = kind == "PAPER" or any(r.simulated for r in records)
        return models.Portfolio.model_validate(
            {
                "account_id": account_id, "base_currency": base,
                "cash": [_money(amount, currency) for currency, amount in cash.items()],
                "equity": _money(equity, base), "gross_exposure": _money(gross, base),
                "net_exposure": _money(value, base), "realized_pnl": _money(realized, base),
                "unrealized_pnl": _money(unrealized, base), "fees_paid": _money(fees, base),
                "reconciliation_status": "EXCEPTION" if cases else "NOT_APPLICABLE",
                "positions_value": _money(value, base) if valued else None,
                "positions_cost": _money(cost, base), "net_pnl": _money(net, base),
                "open_positions": open_count,
                "cash_tracked": bool(cash) or kind == "PAPER" or (kind is None and not records),
                "valuation_complete": complete,
                "cost_basis_method": account.cost_basis_method if account else self._cost_basis.value,
                "source_confidence": _weakest([r.source_confidence for r in records]) if records else "SYNTHETIC",
                "prices_as_of": oldest,
                "absences": [{"field": k, "reason": v} for k, v in sorted(absences.items())],
                "as_of": self._clock(), "mode": "PAPER" if paper or (kind is None and not records) else "RESEARCH",
                "simulated": paper or (kind is None and not records) or any(p.simulated for p in positions),
            }
        )  # fmt: skip

    async def entries(
        self, principal: Principal, account_id: str, *, cursor: str | None, limit: int
    ) -> models.LedgerEntryPage:
        self._may_read(principal, account_id)
        before: int | None = None
        if cursor is not None:
            if not cursor.isascii() or not cursor.isdigit():
                raise ApiError.validation("The cursor is not valid.")
            before = int(cursor)
        async with self._store.transaction(principal.tenant_id) as tx:
            rows = await tx.list_entries(account_id, before, limit + 1)
        page = rows[:limit]
        return models.LedgerEntryPage(
            items=[entry for _, entry in page],
            next_cursor=str(page[-1][0]) if len(rows) > limit else None,
        )

    # -- reports ------------------------------------------------------------------------

    async def create_report(
        self, principal: Principal, request: models.ReportRequest, *, idempotency_key: str
    ) -> models.Report:
        kind, fmt = request.kind.value, request.format.value
        if request.account_id is None:
            raise ApiError.validation("Choose the account the report is for.")
        if principal.actor_type == "SERVICE" or not principal.can_access_account(
            request.account_id
        ):
            raise ApiError.not_found("Account")
        if kind == "TCA_SUMMARY":
            raise ApiError.unsupported(
                "The cost summary report comes from the cost analysis service."
            )
        if fmt not in _MEDIA:
            raise ApiError.unsupported("PDF reports are not available yet. Ask for CSV or JSON.")
        if request.from_ and request.to and request.to <= request.from_:
            raise ApiError.validation("'to' must be after 'from'.")
        request_hash = sha256_hex({"op": "createReport", "request": request.to_wire()})
        account_id = request.account_id
        async with self._store.transaction(principal.tenant_id) as tx:
            earlier = await tx.report_by_key(idempotency_key)
            if earlier is not None:
                if earlier.request_hash != request_hash or earlier.created_by != principal.subject:
                    raise ApiError.idempotency_conflict()
                return self._current(earlier.report)
            account = await tx.get_account(account_id)
            method = account.cost_basis_method if account else self._cost_basis.value
            trades = await tx.trades(account_id)
            start, end = request.from_, request.to
            if kind == "TRADES":
                superseded = {t.supersedes for t in trades if t.supersedes}
                table = reports.trades_table(trades, superseded, start, end)
            elif kind == "PNL":
                closures: list[book.Closure] = []
                for instrument_id in sorted({t.instrument_id for t in trades}):
                    mine = [_to_trade(t) for t in trades if t.instrument_id == instrument_id]
                    closures += book.replay(mine, book.CostBasis(method)).closures
                table = reports.pnl_table(closures, start, end)
            else:
                entries = await tx.all_entries(account_id)
                build = reports.journal_table if kind == "JOURNAL" else reports.entries_table
                table = build(entries, start, end)
            now = self._clock()
            # A paper account's opening balance is simulated too, before its first trade.
            # An account the ledger knows nothing about is labelled as in get_portfolio.
            simulated = any(t.simulated for t in trades) or (
                account.kind == "PAPER" if account is not None and account.kind else not trades
            )
            report_id = new_id("report")
            report = models.Report.model_validate(
                {
                    "report_id": report_id, "kind": kind, "format": fmt, "account_id": account_id,
                    "from": start, "to": end, "row_count": len(table.rows),
                    "schema": f"aadhi.report.{kind.lower()}/v{reports.SCHEMA_VERSION}",
                    "status": "READY", "download_url": f"/v1/reports/{report_id}/content",
                    "expires_at": now + self._report_lifetime, "created_at": now,
                    "simulated": simulated,
                }
            )  # fmt: skip
            content = reports.render(report, table, cost_basis_method=method, simulated=simulated)
            report = report.model_copy(
                update={"content_sha256": hashlib.sha256(content).hexdigest()}
            )
            await tx.insert_report(
                ReportRecord(
                    report=report, idempotency_key=idempotency_key, request_hash=request_hash,
                    created_by=principal.subject, media_type=_MEDIA[fmt],
                ),
                content,
            )  # fmt: skip
            return report

    def _current(self, report: models.Report) -> models.Report:
        """An expired report says so and no longer offers a download."""
        if report.expires_at is not None and self._clock() >= report.expires_at:
            return report.model_copy(update={"download_url": None})
        return report

    @staticmethod
    def _visible(principal: Principal, record: ReportRecord) -> bool:
        account_id = record.report.account_id
        return (
            principal.actor_type != "SERVICE"
            and account_id is not None
            and principal.can_access_account(account_id)
        )

    async def get_report(self, principal: Principal, report_id: str) -> models.Report:
        async with self._store.transaction(principal.tenant_id) as tx:
            found = await tx.get_report(report_id)
        if found is None or not self._visible(principal, found[0]):
            raise ApiError.not_found("Report")
        return self._current(found[0].report)

    async def list_reports(
        self, principal: Principal, *, cursor: str | None, limit: int
    ) -> models.ReportPage:
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await tx.list_reports()
        visible = [r.report for r in records if self._visible(principal, r)]
        if cursor is not None:
            visible = [r for r in visible if r.report_id < cursor]
        page = visible[:limit]
        return models.ReportPage(
            items=[self._current(r) for r in page],
            next_cursor=page[-1].report_id if len(visible) > limit else None,
        )

    async def download_report(self, principal: Principal, report_id: str) -> tuple[bytes, str, str]:
        """The stored file, its media type and a file name."""
        async with self._store.transaction(principal.tenant_id) as tx:
            found = await tx.get_report(report_id)
        if found is None or not self._visible(principal, found[0]):
            raise ApiError.not_found("Report")
        record, content = found
        report = record.report
        if report.expires_at is not None and self._clock() >= report.expires_at:
            raise ApiError.not_found("Report")
        name = f"{report.kind.value.lower()}-{report.report_id}.{report.format.value.lower()}"
        return content, record.media_type, name
