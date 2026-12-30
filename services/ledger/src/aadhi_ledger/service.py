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

import asyncio
import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk import fees as fee_schedules
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event, parse_event
from aadhi_sdk.ids import is_valid_id, new_id
from aadhi_sdk.money import Rounding, divide
from pydantic import ValidationError

from aadhi_ledger import book, checkup, fx, reconcile, reports, settlement
from aadhi_ledger import statement as statements
from aadhi_ledger.ports import Charges, InstrumentTerms, Market, Price
from aadhi_ledger.store import (
    AccountRecord,
    ActionRecord,
    AdjustmentRecord,
    BookingRef,
    ExternalRecord,
    FxRecord,
    InboxRow,
    LedgerStore,
    LotRecord,
    OrderRecord,
    PendingRecord,
    PositionRecord,
    ReportRecord,
    SettlementRecord,
    StatementRecord,
    TradeRecord,
    Tx,
)

__all__ = ["READER_SCOPES", "LedgerService"]

PRODUCER: Final = "ledger"
DEFAULT_BASE_CURRENCY: Final = "INR"
READER_SCOPES: Final = frozenset({"service:risk", "service:tca"})
"""Services that may read an account's portfolio and positions. They change nothing."""
log = logging.getLogger("aadhi.ledger")
SUMMARY_SCOPES: Final = frozenset({"service:control"})
"""The service that may read the portfolio and nothing else of an account, for a person's daily
summary by email (ADR 0087)."""
LIMIT_SCOPES: Final = frozenset({"service:risk"})
"""The service that may read the portfolios of several accounts at once, to watch their limits."""
_PORTFOLIOS_AT_ONCE: Final = 20
SETTLEMENT_SCOPES: Final = frozenset({"service:research"})
"""The service that may read an account's currency and its conversion rate, and nothing else
of the account."""
STATEMENT_SCOPES: Final = frozenset({"service:ingress", "service:oms"})
"""Services that may hand in a venue statement: the import service, which reads broker
files, and the order manager, which talks to venues."""
_SOURCES: Final = {
    topics.IMPORT_TRADE_V1.name: "ingress",
    "import.applied/v1": "ingress",
    topics.TRADE_FILL_V1.name: "oms",
    topics.ORDER_STATE_V1.name: "oms",
    topics.ACCOUNT_OPENED_V1.name: "control",
    topics.MARKET_CORPORATE_ACTION_RECORDED_V1.name: "data",
    topics.MARKET_CORPORATE_ACTION_REMOVED_V1.name: "data",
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
        margined=record.margined,
    )


def _to_action(action: models.CorporateAction) -> book.Action:
    """The action for the booking replay. It takes effect at the start of its ex-date (UTC),
    which is after the last trade before the ex-date and before the first trade on it for
    the markets the platform covers."""
    return book.Action(
        action_id=action.corporate_action_id, type=book.ActionType(action.type.value),
        effective_at=datetime.combine(action.ex_date, time.min, UTC),
        numerator=action.factor_numerator, denominator=action.factor_denominator,
        cash_per_share=action.cash_per_share or _ZERO,
    )  # fmt: skip


_SETTLEMENT_RECHECK: Final = timedelta(seconds=60)
"""How long a contract's settlement prices are taken as up to date before the data service
is asked again. A read inside this time is answered from what is recorded."""
_CORPORATE: Final = (book.ActionType.SPLIT, book.ActionType.BONUS, book.ActionType.DIVIDEND)


def _settlement_actions(
    records: Sequence[SettlementRecord], margined: bool, now: datetime, *, charged: bool
) -> list[book.Action]:
    """The recorded settlement prices of a contract as steps of the booking replay: each
    completed day's price for a future, and the final price at expiry for every contract.
    A price takes effect at the session close it was settled at."""
    found = []
    for record in records:
        if record.settled_at > now:
            continue
        rates: tuple[tuple[str, Decimal, Decimal], ...] = ()
        if record.kind == "FINAL":
            kind = book.ActionType.SETTLEMENT
            # The row says which schedule was in force; whether this position pays by it
            # is its own matter (``charged``): only what was traded on the simulated exchange.
            if charged and record.fee_schedule is not None:
                # A version is never removed, so a recorded one is always found.
                rates = fee_schedules.CONTRACT_SCHEDULES[record.fee_schedule].settlement_rates(
                    "FUTURE" if margined else "OPTION"
                )
        elif margined and record.price > 0:
            kind = book.ActionType.MARK
        else:
            continue
        found.append(
            book.Action(action_id=record.settlement_id, type=kind,
                        effective_at=record.settled_at, price=record.price, fee_rates=rates)
        )  # fmt: skip
    return found


def _funding_moved(lines: Sequence[book.Line]) -> Decimal:
    """Net money a booking moves in the funding account: in is positive."""
    return sum(
        (ln.amount if ln.direction is book.Direction.DEBIT else -ln.amount
         for ln in lines if ln.ledger_account.startswith(reconcile.FUNDING_ACCOUNTS)),
        _ZERO,
    )  # fmt: skip


def _settlement(terms: InstrumentTerms, executed_at: datetime) -> dict[str, Any]:
    """The settlement fields of a trade record, fixed when the trade is recorded."""
    found = settlement.settles(executed_at, terms.asset_class, terms.calendar)
    return {
        "trade_date": found.trade_date, "settlement_date": found.settlement_date,
        "settles_at": found.settles_at, "settlement_cycle": found.cycle,
        "settlement_basis": found.basis, "holidays_considered": found.holidays_considered,
    }  # fmt: skip


def _trade_cash(record: TradeRecord, posted: Mapping[str, Decimal] | None = None) -> Decimal | None:
    """What the trade moves in tracked cash; None when its cash is held at a broker. A
    future's value is not paid: its trade moves its fees and, when it closes, the
    difference in price, which is what the booking posted (``posted``, by trade)."""
    if record.source_type == "IMPORTED_TRADE":
        return None
    if record.margined:
        fees = -sum((amount for _, amount in record.fees), _ZERO)
        return fees if posted is None else posted.get(record.trade_id, _ZERO)
    return reconcile.expected_cash([record])


def _pending(
    effective: Sequence[TradeRecord], actions: Sequence[book.Action], now: datetime,
    posted: Mapping[str, Decimal],
) -> list[PendingRecord]:  # fmt: skip
    """The trades not settled at ``now``, with the quantity each will deliver. A split or
    bonus since the trade scales what is still to come, as it scales what is held."""
    found = []
    for record in effective:
        if record.settles_at is None or record.settles_at <= now:
            continue
        quantity = record.quantity
        for action in sorted(actions, key=lambda a: a.effective_at):
            if (
                action.type in (book.ActionType.SPLIT, book.ActionType.BONUS)
                and record.executed_at < action.effective_at <= now
            ):
                quantity, _ = book.scaled(quantity, action)
        found.append(
            PendingRecord(
                trade_id=record.trade_id, settles_at=record.settles_at,
                quantity=quantity if record.side is models.Side.BUY else -quantity,
                cash=_trade_cash(record, posted),
            )
        )  # fmt: skip
    return found


@dataclass(slots=True)
class _Incoming:
    envelope: models.EventEnvelope
    account_id: str
    trade: TradeRecord | None = None
    park: str | None = None
    opened: models.AccountOpened | None = None
    order: models.Order | None = None
    action: models.CorporateAction | None = None
    retry: bool = False
    """Parked earlier and tried again now. If it still cannot be booked nothing new is
    recorded: its case is already open."""


class LedgerService:
    def __init__(
        self,
        store: LedgerStore,
        market: Market,
        *,
        charges: Charges | None = None,
        cost_basis: book.CostBasis = book.CostBasis.FIFO,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        report_lifetime: timedelta = timedelta(hours=24),
        fill_grace: timedelta = reconcile.GRACE,
    ) -> None:
        self._store = store
        self._market = market
        self._charges = charges
        self._cost_basis = cost_basis
        self._clock = clock
        self._report_lifetime = report_lifetime
        self._fill_grace = fill_grace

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
            elif isinstance(payload, models.Order):
                item.order = payload
            elif isinstance(payload, models.CorporateAction):
                item.action = payload

        parked = groups_written = 0
        by_account: dict[str, list[_Incoming]] = {}
        for item in incoming:
            if item.action is None:
                by_account.setdefault(item.account_id, []).append(item)
        async with self._store.transaction(principal.tenant_id) as tx:
            # A corporate action belongs to no account: it is kept for the workspace, and
            # every account that has traded the instrument is booked again.
            applied, duplicates, changed = await self._apply_actions(
                tx, [i for i in incoming if i.action is not None], now
            )
            touched: dict[str, set[str]] = {}
            for instrument_id in sorted(changed):
                for account_id in await tx.accounts_trading(instrument_id):
                    touched.setdefault(account_id, set()).add(instrument_id)
            for account_id in sorted(by_account.keys() | touched.keys()):
                await tx.lock_account(account_id)
                a, d, p, g = await self._apply_account(
                    tx, principal.tenant_id, account_id, by_account.get(account_id, []), now,
                    touched.get(account_id, set()),
                )  # fmt: skip
                applied, duplicates, parked, groups_written = applied + a, duplicates + d, parked + p, groups_written + g  # fmt: skip
        return models.LedgerEventResult(
            received=len(batch.events), applied=applied, duplicates=duplicates, parked=parked,
            posting_groups=groups_written,
        )  # fmt: skip

    @staticmethod
    def _check_terms(
        instrument_id: str, currency: str, quantity: Decimal, price: Decimal,
        terms: dict[str, InstrumentTerms], executed_at: datetime,
    ) -> str | None:  # fmt: skip
        found = terms.get(instrument_id)
        if found is None:
            return f"Instrument {instrument_id} is not in the instrument list."
        if found.currency != currency:
            return f"The trade is priced in {currency} but {found.symbol} is quoted in {found.currency}."
        if quantity <= 0 or price < 0:
            return "The trade has a quantity or price that cannot be booked."
        if found.expiry is not None and executed_at >= found.expiry:
            return f"The trade is timed at or after {found.symbol} ended ({found.expiry.isoformat()}); a contract cannot be traded after its expiry."  # fmt: skip
        return None

    def _from_import(
        self, envelope: models.EventEnvelope, t: models.ImportedTrade,
        terms: dict[str, InstrumentTerms], now: datetime,
    ) -> tuple[TradeRecord | None, str | None]:  # fmt: skip
        problem = self._check_terms(
            t.instrument_id, t.price.currency, t.quantity, t.price.amount, terms, t.executed_at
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
            price_source=terms[t.instrument_id].price_source,
            margined=terms[t.instrument_id].margined, expiry=terms[t.instrument_id].expiry,
            settles=terms[t.instrument_id].settles,
            **_settlement(terms[t.instrument_id], t.executed_at),
        ), None  # fmt: skip

    def _from_fill(
        self, envelope: models.EventEnvelope, f: models.Fill,
        terms: dict[str, InstrumentTerms], now: datetime,
    ) -> tuple[TradeRecord | None, str | None]:  # fmt: skip
        problem = self._check_terms(
            f.instrument_id, f.price.currency, f.quantity, f.price.amount, terms, f.executed_at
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
            price_source=terms[f.instrument_id].price_source,
            margined=terms[f.instrument_id].margined, expiry=terms[f.instrument_id].expiry,
            settles=terms[f.instrument_id].settles,
            **_settlement(terms[f.instrument_id], f.executed_at),
        ), None  # fmt: skip

    @staticmethod
    async def _apply_actions(
        tx: Tx, items: list[_Incoming], now: datetime
    ) -> tuple[int, int, set[str]]:
        """Keep each corporate action, or mark it removed. Returns the instruments whose
        bookings may change."""
        done = await tx.inbox_known([i.envelope.event_id for i in items])
        applied = duplicates = 0
        changed: set[str] = set()
        inbox: list[InboxRow] = []
        for item in items:
            action = item.action
            assert action is not None
            if item.envelope.event_id in done:
                duplicates += 1
                continue
            done.add(item.envelope.event_id)
            removal = item.envelope.event_type == topics.MARKET_CORPORATE_ACTION_REMOVED_V1.name
            known = await tx.get_action(action.corporate_action_id)
            if removal:
                await tx.put_action(ActionRecord(action=action, removed=True))
            elif known is None or not known.removed:
                await tx.put_action(ActionRecord(action=action))
            # A recording that arrives after its own removal changes nothing.
            changed.add(action.instrument_id)
            applied += 1
            inbox.append(
                InboxRow(
                    event_id=item.envelope.event_id, event_type=item.envelope.event_type,
                    account_id="", status="APPLIED", envelope=item.envelope.to_wire(),
                    received_at=now,
                )
            )  # fmt: skip
        await tx.inbox_add(inbox)
        return applied, duplicates, changed

    async def _apply_account(
        self, tx: Tx, tenant_id: str, account_id: str, items: list[_Incoming], now: datetime,
        touched: set[str] = frozenset(),  # type: ignore[assignment]
    ) -> tuple[int, int, int, int]:  # fmt: skip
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
        affected: set[str] = set(touched)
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
            for closed in await tx.resolve_cases(item.envelope.event_id, now):
                announcements.append((topics.RECONCILE_RESOLVED_V1, closed, item.envelope))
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

        for told in [i.order for i in items if i.order and i.envelope.event_id in newly]:
            await self._note_order(tx, told, now)
        # After the books are up to date: every final order still to be reconciled, and any
        # order that has just received a fill, however it was found before.
        outcomes = await self._reconcile(
            tx, account_id, {t.order_id for t in fresh if t.order_id}, now
        )

        first = await tx.reserve_sequences(
            account_id, len(groups) + len(announcements) + len(outcomes)
        )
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
        events += [
            new_event(
                topics.RECONCILE_OUTCOME_V1,
                outcome,
                producer=PRODUCER,
                tenant_id=tenant_id,
                correlation_id=outcome.decision_id,
                sequence=first + len(groups) + len(announcements) + n,
                event_time=now,
                simulated=outcome.simulated,
            )
            for n, outcome in enumerate(outcomes)
        ]
        await tx.add_events(events)
        return applied, duplicates, parked, len(groups)

    @staticmethod
    async def _note_order(tx: Tx, told: models.Order, now: datetime) -> None:
        """Keep the newest state of an order. States can arrive out of order."""
        known = await tx.get_order(told.order_id)
        if known is not None and known.state_sequence >= told.state_sequence:
            return
        final = told.state.value in reconcile.FINAL_STATES
        await tx.put_order(
            OrderRecord(
                order_id=told.order_id, account_id=told.account_id,
                decision_id=told.intent.decision_id, instrument_id=told.intent.instrument_id,
                side=told.intent.side, state=told.state.value,
                state_sequence=told.state_sequence, filled_quantity=told.filled_quantity,
                simulated=told.simulated,
                final_since=((known.final_since if known else None) or now) if final else None,
                outcome=known.outcome if known else None,
                outcome_digest=known.outcome_digest if known else None,
            )
        )  # fmt: skip

    async def _reconcile(
        self, tx: Tx, account_id: str, filled_orders: set[str], now: datetime
    ) -> list[models.OrderReconciliation]:
        """Compare each final order of the account with the books (see ``reconcile``)."""
        orders = {o.order_id: o for o in await tx.unreconciled_orders(account_id)}
        for order_id in sorted(filled_orders - orders.keys()):
            again = await tx.get_order(order_id)
            if again is not None and again.final_since is not None and again.decision_id:
                orders[order_id] = again
        if not orders:
            return []
        parked: dict[str, int] = {}
        for row in await tx.parked([account_id]):
            payload = row.envelope.get("payload")
            if row.event_type == topics.TRADE_FILL_V1.name and isinstance(payload, dict):
                order_id = str(payload.get("order_id"))
                parked[order_id] = parked.get(order_id, 0) + 1
        positions = {p.instrument_id: p for p in await tx.positions(account_id)}
        every = await tx.trades(account_id)
        outcomes: list[models.OrderReconciliation] = []
        for order in orders.values():
            fills = [t for t in every if t.order_id == order.order_id]
            in_force = book.effective_trades(
                _to_trade(t) for t in every if t.instrument_id == order.instrument_id
            )
            acted = [
                a
                for a in (_to_action(r.action) for r in await tx.actions(order.instrument_id))
                if a.effective_at <= now
            ]
            held = positions.get(order.instrument_id)
            if held is not None and held.settles:
                acted += _settlement_actions(
                    await tx.settlement_prices(order.instrument_id),
                    held.margined,
                    now,
                    charged=held.simulated,
                )
            posted: Decimal | None = _ZERO
            expected: Decimal | None = None
            refs: dict[str, dict[str, BookingRef]] = {}
            if held is not None and held.margined:
                # A future's fill moves no cash for its value, so there is nothing to
                # compare fill by fill: the whole instrument is compared instead.
                total = _ZERO
                for booked in (await tx.bookings(account_id, order.instrument_id)).values():
                    for entry in await tx.group_entries(booked.posting_group_id):
                        if entry.ledger_account.startswith(reconcile.FUNDING_ACCOUNTS):
                            amount = entry.amount.amount
                            total += amount if entry.direction.value == "DEBIT" else -amount
                posted = total
                mine = {t.trade_id for t in in_force}
                traded = [t for t in every if t.trade_id in mine]
                charged = sum((amount for t in traded for _, amount in t.fees), _ZERO)
                expected = reconcile.expected_margined_cash(
                    traded,
                    held.cost_basis if held.quantity > 0 else -held.cost_basis,
                    held.fees - charged,
                )
            for fill in [] if expected is not None else fills:
                if fill.instrument_id not in refs:
                    refs[fill.instrument_id] = await tx.bookings(account_id, fill.instrument_id)
                ref = refs[fill.instrument_id].get(fill.trade_id)
                if ref is None or posted is None:
                    posted = None
                    continue
                for entry in await tx.group_entries(ref.posting_group_id):
                    if entry.ledger_account.startswith(reconcile.FUNDING_ACCOUNTS):
                        amount = entry.amount.amount
                        posted += amount if entry.direction.value == "DEBIT" else -amount
            checks = reconcile.compare(
                reconcile.Evidence(
                    order=order, fills=fills, unbooked=parked.get(order.order_id, 0),
                    expected_position=reconcile.expected_position(in_force, acted),
                    traded=bool(in_force),
                    position=None if held is None else held.quantity, cash_posted=posted,
                    cash_expected=expected,
                ),
                now, grace=self._fill_grace,
            )  # fmt: skip
            if checks is None:
                continue
            digest = reconcile.digest(checks, order.state)
            if digest == order.outcome_digest:
                continue
            outcome = reconcile.finding(order, checks, now)
            await tx.add_reconciliation(outcome)
            await tx.put_order(
                order.model_copy(update={"outcome": outcome.status.value, "outcome_digest": digest})
            )
            outcomes.append(outcome)
        return outcomes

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
        elif account.kind is None:
            # The account's trades arrived before its announcement, so it was created with
            # the first trade's currency as a stand-in. The announcement is the authority.
            account = account.model_copy(
                update={
                    "kind": opened.kind.value, "base_currency": opened.base_currency,
                    "opened_at": opened.opened_at,
                }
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
        self, tx: Tx, account: AccountRecord, instrument_id: str, now: datetime,
        *, checked_at: datetime | None = None,
    ) -> list[models.PostingGroup]:  # fmt: skip
        """Bring the postings of one instrument in line with its trades, and for a future
        or option with the settlement prices recorded for it. ``checked_at`` is given when
        the data service has just been asked for those prices."""
        records = await tx.trades(account.account_id, instrument_id)
        by_id = {r.trade_id: r for r in records}
        superseded_by = {r.supersedes: r.trade_id for r in records if r.supersedes}
        actions = [_to_action(r.action) for r in await tx.actions(instrument_id)]
        due = {a.action_id: a for a in actions if a.effective_at <= now}
        margined = any(r.margined for r in records)
        settles = any(r.settles for r in records)
        settled: dict[str, SettlementRecord] = {}
        if settles:
            settled = {
                r.settlement_id: r
                for r in await tx.settlement_prices(instrument_id)
                if r.settled_at <= now
            }
            due |= {
                a.action_id: a
                for a in _settlement_actions(
                    list(settled.values()),
                    margined,
                    now,
                    charged=any(r.simulated for r in records),
                )
            }
            if checked_at is None:
                checked_at = next(
                    (p.settlement_checked_at for p in await tx.positions(account.account_id)
                     if p.instrument_id == instrument_id),
                    None,
                )  # fmt: skip
        result = book.replay(
            [_to_trade(r) for r in records], book.CostBasis(account.cost_basis_method),
            due.values(),
        )  # fmt: skip
        effective = [
            by_id[t.trade_id] for t in book.effective_trades(_to_trade(r) for r in records)
        ]
        simulated = any(r.simulated for r in effective)
        current = await tx.bookings(account.account_id, instrument_id)
        wanted = {b.trade_id: b for b in result.bookings}
        groups: list[models.PostingGroup] = []

        for trade_id, ref in current.items():
            booking = wanted.get(trade_id)
            if booking is not None and booking.digest == ref.digest:
                continue
            if trade_id in superseded_by:
                reason = f"Trade {trade_id} was corrected by {superseded_by[trade_id]}."
            elif trade_id in by_id:
                reason = "An earlier trade or a corporate action was added or corrected, which changes what this trade closes."  # fmt: skip
            elif trade_id in due:
                reason = (
                    "An earlier trade was added or corrected, which changes what this settlement pays."
                    if trade_id in settled
                    else "An earlier trade was added or corrected, which changes what this corporate action applies to."
                )  # fmt: skip
            else:
                reason = f"Corporate action {trade_id} was removed."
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
                    simulated=by_id[trade_id].simulated if trade_id in by_id else simulated,
                )
            )  # fmt: skip
            await tx.set_booking(account.account_id, instrument_id, trade_id, None)

        for booking in result.bookings:
            ref_now = current.get(booking.trade_id)
            if (ref_now is not None and ref_now.digest == booking.digest) or not booking.lines:
                continue
            record = by_id.get(booking.trade_id)
            action = due.get(booking.trade_id)
            assert record is not None or action is not None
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
                        "effective_at": record.executed_at if record else action.effective_at,  # type: ignore[union-attr]
                        "instrument_id": instrument_id,
                        "source_type": "FEE"
                        if line.ledger_account.startswith("fees:")
                        else (record.source_type if record else "ADJUSTMENT"),
                        "source_id": booking.trade_id,
                        "simulated": record.simulated if record else simulated,
                    }
                )
                for line in booking.lines
            ]
            groups.append(
                models.PostingGroup(
                    posting_group_id=group_id, account_id=account.account_id, entries=entries,
                    posted_at=now, simulated=record.simulated if record else simulated,
                    reason="Booked again after a correction."
                    if ref_now is not None
                    else (None if record else self._action_reason(booking.trade_id, settled)),
                )
            )  # fmt: skip
            await tx.set_booking(
                account.account_id, instrument_id, booking.trade_id,
                BookingRef(group_id, booking.digest),
            )  # fmt: skip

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
                simulated=simulated,
                price_source=next((r.price_source for r in effective if r.price_source), None),
                imported_only=all(r.source_type == "IMPORTED_TRADE" for r in effective),
                last_trade_at=max(r.executed_at for r in effective), updated_at=now,
                adjustments=[
                    AdjustmentRecord(
                        corporate_action_id=a.action_id, type=a.type.value,
                        ex_date=a.effective_at.date(), quantity_before=a.quantity_before,
                        quantity_after=a.quantity_after,
                        fraction_not_carried=a.fraction_not_carried,
                        cash=a.cash if a.type is book.ActionType.DIVIDEND else None,
                    )
                    for a in result.adjustments
                    if a.type in _CORPORATE
                ],
                dividends=result.income,
                next_action_at=min(
                    (a.effective_at for a in actions if a.effective_at > now), default=None
                ),
                pending=_pending(
                    effective, list(due.values()), now,
                    {b.trade_id: _funding_moved(b.lines) for b in result.bookings},
                ),
                margined=margined, settles=settles,
                expiry=next((r.expiry for r in effective if r.expiry is not None), None),
                first_trade_at=min(r.executed_at for r in effective),
                settled_through=max((r.trading_date for r in settled.values()), default=None),
                settlements_booked=sorted(settled),
                settlement_checked_at=checked_at,
                final_settlement=next((r for r in settled.values() if r.kind == "FINAL"), None),
            )
        )  # fmt: skip
        return groups

    @staticmethod
    def _action_reason(action_id: str, settled: Mapping[str, SettlementRecord]) -> str:
        record = settled.get(action_id)
        if record is None:
            return f"Corporate action {action_id}."
        day, price = record.trading_date.isoformat(), f"{record.price} {record.currency}"
        if record.kind == "FINAL":
            return f"Final settlement at expiry on {day}, at {price}. The contract has ended."
        return f"Daily settlement of {day}, at {price}."

    async def _publish(
        self, tx: Tx, tenant_id: str, account_id: str, groups: list[models.PostingGroup],
        now: datetime,
    ) -> None:  # fmt: skip
        await tx.insert_groups(groups)
        first = await tx.reserve_sequences(account_id, len(groups))
        await tx.add_events(
            [
                new_event(
                    topics.LEDGER_POSTED_V1, group, producer=PRODUCER, tenant_id=tenant_id,
                    correlation_id=group.posting_group_id, sequence=first + n, event_time=now,
                )
                for n, group in enumerate(groups)
            ]
        )  # fmt: skip

    async def _settle_contracts(self, tenant_id: str, account_id: str, authorization: str) -> None:
        """Bring the account's futures and options up to the settlement prices the data
        service states: each completed day's price for a future, the final price for any
        contract that has ended. Done before positions are read, so that a contract past
        its expiry is never shown as still open at a price nobody can trade.

        The prices are asked for outside any transaction and recorded as facts before
        anything is booked against them. When the data service cannot answer, nothing is
        booked: the position stays as it was and its current price is simply absent."""
        now = self._clock()
        async with self._store.transaction(tenant_id) as tx:
            wanted = {
                r.instrument_id: r
                for r in await tx.positions(account_id)
                if r.settles
                and r.first_trade_at is not None
                and (
                    r.settlement_checked_at is None
                    or (
                        now - r.settlement_checked_at >= _SETTLEMENT_RECHECK
                        and (
                            # Something was booked since the prices were last asked for. A
                            # late fill can bring days before the first trade with it, also
                            # when the contract is closed by now or has ended.
                            r.settlement_checked_at < r.updated_at
                            # Otherwise only a contract still held has days to come.
                            or (r.quantity != 0 and r.final_settlement is None)
                        )
                    )
                )
            }
        if not wanted:
            return
        ids = sorted(wanted)
        day = timedelta(days=1)
        answers = await asyncio.gather(
            *(
                self._market.settlement_prices(
                    i, wanted[i].first_trade_at.astimezone(UTC).date() - day,  # type: ignore[union-attr]
                    now.astimezone(UTC).date() + day, authorization=authorization,
                )
                for i in ids
            )
        )  # fmt: skip
        stated: dict[str, list[SettlementRecord]] = {}
        for instrument_id, answer in zip(ids, answers, strict=True):
            if answer is None:
                continue
            # A price for another instrument or in another currency is not a fact about
            # this contract: nothing is booked from an answer that holds one.
            if any(
                p.instrument_id != instrument_id or p.currency != wanted[instrument_id].currency
                for p in answer
            ):
                continue
            stated[instrument_id] = [
                SettlementRecord(
                    instrument_id=instrument_id, trading_date=p.trading_date,
                    settled_at=p.settled_at, kind=p.kind.value, price=p.price,
                    currency=p.currency, underlying_price=p.underlying_price,
                    data_source=p.data_source.value, recorded_at=now,
                    # The schedule of the simulated exchange in force now: a fact about the
                    # exchange, kept with the price whoever asked first.
                    fee_schedule=fee_schedules.SIM_CONTRACTS.version
                    if p.kind.value == "FINAL"
                    else None,
                )
                for p in answer
            ]  # fmt: skip
        if not stated:
            return
        async with self._store.transaction(tenant_id) as tx:
            account = await tx.get_account(account_id)
            if account is None:
                return
            await tx.lock_account(account_id)
            current = {r.instrument_id: r for r in await tx.positions(account_id)}
            groups: list[models.PostingGroup] = []
            for instrument_id, records in stated.items():
                await tx.add_settlement_prices(records)
                position = current.get(instrument_id)
                if position is None:
                    continue
                # Compared by what was booked, not by the newest day: a fill that arrives
                # late and is dated before the first trade brings earlier days with it.
                recorded = sorted(
                    r.settlement_id
                    for r in await tx.settlement_prices(instrument_id)
                    if r.settled_at <= now
                )
                if recorded == position.settlements_booked:
                    await tx.put_position(
                        position.model_copy(update={"settlement_checked_at": now})
                    )
                    continue
                groups += await self._rebook(tx, account, instrument_id, now, checked_at=now)
            await self._publish(tx, tenant_id, account_id, groups, now)

    # -- reading ------------------------------------------------------------------------

    async def _positions(self, tx: Tx, tenant_id: str, account_id: str) -> list[PositionRecord]:
        """The account's positions, after applying any recorded corporate action whose
        ex-date has arrived since the instrument was last booked."""
        records = await tx.positions(account_id)
        now = self._clock()
        late = [r for r in records if r.next_action_at is not None and r.next_action_at <= now]
        account = await tx.get_account(account_id) if late else None
        if account is None:
            return records
        await tx.lock_account(account_id)
        groups: list[models.PostingGroup] = []
        for record in late:
            groups += await self._rebook(tx, account, record.instrument_id, now)
        await self._publish(tx, tenant_id, account_id, groups, now)
        return await tx.positions(account_id)

    def _position(
        self, record: PositionRecord, price: Price | None, now: datetime
    ) -> models.Position:
        cur = record.currency
        pending = [p for p in record.pending if p.settles_at > now]
        unsettled = sum((p.quantity for p in pending), _ZERO)
        data: dict[str, Any] = {
            "account_id": record.account_id, "instrument_id": record.instrument_id,
            "quantity": record.quantity, "average_cost": _money(record.average_cost, cur),
            "realized_pnl": _money(record.realized_pnl, cur),
            "cost_basis": _money(record.cost_basis, cur),
            "contract_multiplier": record.multiplier, "fees_paid": _money(record.fees, cur),
            "source_confidence": record.source_confidence, "as_of": now,
            "simulated": record.simulated, "price_stale": False, "notes": [], "absences": [],
            "dividends": _money(record.dividends, cur),
            "unsettled_quantity": unsettled, "settled_quantity": record.quantity - unsettled,
            "next_settlement_at": min((p.settles_at for p in pending), default=None),
            "price_source": record.price_source,
            "sharing_notice": sharing.notice([record.price_source]),
            "margined": record.margined, "expiry": record.expiry,
            "settled_through": record.settled_through,
            "final_settlement_price": None
            if record.final_settlement is None
            else _money(record.final_settlement.price, record.final_settlement.currency),
            "adjustments": [
                {
                    "corporate_action_id": a.corporate_action_id, "type": a.type,
                    "ex_date": a.ex_date, "quantity_before": a.quantity_before,
                    "quantity_after": a.quantity_after,
                    "fraction_not_carried": a.fraction_not_carried,
                    "cash": None if a.cash is None else _money(a.cash, cur),
                }
                for a in record.adjustments
            ],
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
                for name in ("market_price", "market_value", "notional_value", "unrealized_pnl")
            ]
            return models.Position.model_validate(data)
        value, unrealized = book.unrealized_pnl(
            record.quantity, record.cost_basis, price.price, record.multiplier
        )
        # A future is not paid for, so it is not worth its full contract value: what it is
        # worth to its holder is the difference since it was last settled.
        data |= {
            "market_price": _money(price.price, cur),
            "market_value": _money(unrealized if record.margined else value, cur),
            "notional_value": _money(value, cur),
            "unrealized_pnl": _money(unrealized, cur), "price_stale": price.stale,
            "price_as_of": price.as_of, "simulated": record.simulated or price.synthetic,
        }  # fmt: skip
        return models.Position.model_validate(data)

    async def _priced(
        self,
        records: Sequence[PositionRecord],
        authorization: str,
        known: dict[str, Price] | None = None,
    ) -> list[models.Position]:
        """``known`` are prices that the same request has just asked for. What is found now is
        added to them; a price that is missing is asked for again by whoever needs it next."""
        known = {} if known is None else known
        open_ids = {r.instrument_id for r in records if r.quantity != 0}
        prices = {i: known[i] for i in open_ids if i in known}
        if wanted := open_ids - prices.keys():
            found = await self._market.prices(wanted, authorization=authorization)
            prices |= found
            known |= {i: price for i, price in found.items() if price.absence is None}
        # A position booked before price sources were kept is marked from what the quote
        # says about itself, so a current value never goes out without its line.
        unmarked = {
            r.instrument_id
            for r in records
            if r.price_source is None
            and (price := prices.get(r.instrument_id)) is not None
            and price.restricted
        }
        terms = await self._market.terms(unmarked, authorization=authorization) if unmarked else {}
        now = self._clock()
        return [
            self._position(
                r.model_copy(update={"price_source": terms[r.instrument_id].price_source})
                if r.instrument_id in terms
                else r,
                prices.get(r.instrument_id),
                now,
            )
            for r in records
        ]

    async def positions(
        self, principal: Principal, account_id: str, *, cursor: str | None, limit: int,
        include_closed: bool, authorization: str,
    ) -> models.PositionPage:  # fmt: skip
        self._may_read(principal, account_id)
        await self._settle_contracts(principal.tenant_id, account_id, authorization)
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await self._positions(tx, principal.tenant_id, account_id)
        chosen = [
            r for r in records
            if (include_closed or r.quantity != 0) and (cursor is None or r.instrument_id > cursor)
        ]  # fmt: skip
        page = chosen[:limit]
        return models.PositionPage(
            items=await self._priced(page, authorization),
            next_cursor=page[-1].instrument_id if len(chosen) > limit else None,
        )

    async def portfolios(
        self, principal: Principal, account_ids: Sequence[str], *, authorization: str
    ) -> models.PortfolioList:
        """``portfolio`` for each account, with one question for the prices they share."""
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(LIMIT_SCOPES):
            raise ApiError.forbidden()
        if len(account_ids) > _PORTFOLIOS_AT_ONCE or not all(map(is_valid_id, account_ids)):
            raise ApiError.validation(f"Name at most {_PORTFOLIOS_AT_ONCE} accounts by their IDs.")
        known: dict[str, Price] = {}
        items = []
        for account_id in dict.fromkeys(account_ids):
            try:
                items.append(
                    await self.portfolio(
                        principal, account_id, authorization=authorization, known=known
                    )
                )
            except ApiError as error:
                log.warning("a portfolio is left out", extra={"fields": {"account_id": account_id, "status": error.status}})  # fmt: skip
        return models.PortfolioList(items=items)

    async def portfolio(
        self, principal: Principal, account_id: str, *, authorization: str,
        known: dict[str, Price] | None = None,
    ) -> models.Portfolio:  # fmt: skip
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(SUMMARY_SCOPES):
            self._may_read(principal, account_id)
        await self._settle_contracts(principal.tenant_id, account_id, authorization)
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await self._positions(tx, principal.tenant_id, account_id)
            account = await tx.get_account(account_id)
            cases = await tx.open_cases(account_id)
            balances = await tx.balances(account_id)
            statement = await tx.list_statements(account_id, before=None, limit=1)
            base = account.base_currency if account else DEFAULT_BASE_CURRENCY
            rates = fx.Rates(await tx.fx_rates(account_id), base)
            method = book.CostBasis(
                account.cost_basis_method if account else self._cost_basis.value
            )
            # Profit, loss and fees made in another currency, each part converted at the
            # rate in force when it arose; None where a rate is missing.
            abroad: dict[str, tuple[Decimal, Decimal] | None] = {}
            for record in records:
                if record.currency == base:
                    continue
                trades = [_to_trade(t) for t in await tx.trades(account_id, record.instrument_id)]
                due = [
                    a
                    for a in (_to_action(r.action) for r in await tx.actions(record.instrument_id))
                    if a.effective_at <= record.updated_at
                ]
                if record.settles:
                    due += _settlement_actions(
                        await tx.settlement_prices(record.instrument_id), record.margined,
                        record.updated_at, charged=record.simulated,
                    )  # fmt: skip
                abroad[record.instrument_id] = fx.converted(
                    book.replay(trades, method, due), trades, record.currency, rates
                )
        positions = await self._priced(records, authorization, known)
        now = self._clock()
        absences: dict[str, models.AbsenceReason] = {}
        value = unrealized = gross = exposure = cost = realized = fees = _ZERO
        valued = 0
        oldest: datetime | None = None
        open_count = 0
        used: dict[str, models.FxRate] = {}
        with book.exact():
            for record, position in zip(records, positions, strict=True):
                factor = Decimal(1)
                if record.currency != base:
                    current = rates.at(record.currency, now)
                    earlier = abroad[record.instrument_id]
                    if earlier is None or (current is None and record.quantity != 0):
                        # Without a recorded rate another currency is left out of the
                        # totals and named, not converted at a guessed rate.
                        absences[f"fx:{record.currency}"] = Absent.NOT_YET_AVAILABLE
                        continue
                    realized += earlier[0]
                    fees += earlier[1]
                    if current is not None and record.quantity != 0:
                        used[record.currency] = current
                        factor = current.rate
                else:
                    realized += record.realized_pnl
                    fees += record.fees
                if record.quantity == 0:
                    continue
                open_count += 1
                if not record.margined:  # a future is not paid for: it has no cost
                    cost += record.cost_basis * factor
                notional = position.notional_value
                if position.market_value is None or position.unrealized_pnl is None or notional is None:  # fmt: skip
                    reason = (
                        position.absences[0].reason
                        if position.absences
                        else Absent.NOT_YET_AVAILABLE
                    )
                    absences.setdefault(f"market_value:{record.instrument_id}", reason)
                    continue
                valued += 1
                value += position.market_value.amount * factor
                # Exposure is the full contract value, also where only a margin is put up.
                exposure += notional.amount * factor
                gross += abs(notional.amount) * factor
                unrealized += position.unrealized_pnl.amount * factor
                if position.price_as_of and (oldest is None or position.price_as_of < oldest):
                    oldest = position.price_as_of
            cash = {
                name.split(":", 1)[1]: amount
                for name, amount in sorted(balances.items())
                if name.startswith("cash:")
            }
            equity = cash.get(base, _ZERO) + value
            for currency, amount in cash.items():
                if currency == base:
                    continue
                current = rates.at(currency, now)
                if current is None:
                    absences[f"fx:{currency}"] = Absent.NOT_YET_AVAILABLE
                    continue
                used[currency] = current
                equity += amount * current.rate
            waiting: dict[str, list[tuple[datetime, Decimal]]] = {}
            for record in records:
                for p in record.pending:
                    if p.cash is not None and p.settles_at > now:
                        waiting.setdefault(record.currency, []).append((p.settles_at, p.cash))
            cash_settlement = [
                {
                    "currency": currency,
                    "unsettled": _money(owed := sum((c for _, c in due), _ZERO), currency),
                    "settled": _money(amount - owed, currency),
                    "next_settlement_at": min((at for at, _ in due), default=None),
                }
                for currency, amount in cash.items()
                for due in [waiting.get(currency, [])]
            ]
            net = realized + unrealized - fees
        complete = not absences
        if not complete:
            worst = Absent.NOT_LICENSED if Absent.NOT_LICENSED in absences.values() else Absent.NOT_YET_AVAILABLE  # fmt: skip
            for name in ("equity", "unrealized_pnl", "gross_exposure", "net_exposure", "net_pnl"):
                absences[name] = worst
        kind = account.kind if account else None
        paper = kind == "PAPER" or any(r.simulated for r in records)
        differed = bool(statement) and statement[0].result.status.value == "EXCEPTION"
        reconciliation_status = (
            "EXCEPTION" if cases or differed else "RECONCILED" if statement else "NOT_APPLICABLE"
        )
        return models.Portfolio.model_validate(
            {
                "account_id": account_id, "base_currency": base,
                "cash": [_money(amount, currency) for currency, amount in cash.items()],
                "equity": _money(equity, base), "gross_exposure": _money(gross, base),
                "net_exposure": _money(exposure, base), "realized_pnl": _money(realized, base),
                "unrealized_pnl": _money(unrealized, base), "fees_paid": _money(fees, base),
                "reconciliation_status": reconciliation_status,
                "positions_value": _money(value, base) if valued else None,
                "positions_cost": _money(cost, base), "net_pnl": _money(net, base),
                "open_positions": open_count,
                "cash_settlement": cash_settlement,
                "price_sources": sharing.sources(p.price_source for p in positions),
                "sharing_notice": sharing.notice(p.price_source for p in positions),
                "fx_rates": [
                    {
                        "from_currency": currency, "to_currency": base, "rate": rate.rate,
                        "as_of": rate.as_of, "origin": rate.origin,
                        "stale": now - rate.as_of > fx.STALE_AFTER,
                    }
                    for currency, rate in sorted(used.items())
                ],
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
            # The provider of each instrument whose figures may not be passed on.
            restricted = {
                p.instrument_id: p.price_source
                for p in await tx.positions(account_id)
                if p.price_source
            }
        page = rows[:limit]
        items = [
            entry.model_copy(
                update={"price_source": source, "sharing_notice": sharing.notice([source])}
            )
            if (source := restricted.get(entry.instrument_id or ""))
            else entry
            for _, entry in page
        ]
        return models.LedgerEntryPage(
            items=items,
            price_sources=sharing.sources(e.price_source for e in items),
            sharing_notice=sharing.notice(e.price_source for e in items),
            next_cursor=str(page[-1][0]) if len(rows) > limit else None,
        )

    async def reconciliations(
        self, principal: Principal, account_id: str, *, order_id: str | None,
        cursor: str | None, limit: int,
    ) -> models.OrderReconciliationPage:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            rows = await tx.list_reconciliations(
                account_id, order_id=order_id, before=cursor, limit=limit + 1
            )
        page = rows[:limit]
        return models.OrderReconciliationPage(
            items=page, next_cursor=page[-1].reconciliation_id if len(rows) > limit else None
        )

    async def settlements(
        self, principal: Principal, account_id: str, *, status: str | None,
        cursor: str | None, limit: int,
    ) -> models.SettlementPage:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            records = await tx.trades(account_id)
        superseded = {r.supersedes for r in records if r.supersedes}
        now = self._clock()
        rows = []
        for r in sorted(
            (r for r in records if r.trade_id not in superseded),
            key=lambda r: (r.executed_at, r.ordinal, r.trade_id), reverse=True,
        ):  # fmt: skip
            state = "PENDING" if r.settles_at is not None and r.settles_at > now else "SETTLED"
            if status is None or status == state:
                rows.append((r, state))
        if cursor is not None:
            at = next((n for n, (r, _) in enumerate(rows) if r.trade_id == cursor), None)
            if at is None:
                raise ApiError.validation("The cursor is not valid.")
            rows = rows[at + 1 :]
        page = rows[:limit]
        # What a future's trade moved is what its booking posted, not its value.
        posted: dict[str, Decimal] = {}
        if any(r.margined for r, _ in page):
            async with self._store.transaction(principal.tenant_id) as tx:
                for instrument_id in sorted({r.instrument_id for r, _ in page if r.margined}):
                    for trade_id, ref in (await tx.bookings(account_id, instrument_id)).items():
                        posted[trade_id] = sum(
                            (e.amount.amount if e.direction.value == "DEBIT" else -e.amount.amount
                             for e in await tx.group_entries(ref.posting_group_id)
                             if e.ledger_account.startswith(reconcile.FUNDING_ACCOUNTS)),
                            _ZERO,
                        )  # fmt: skip
        items = []
        for r, state in page:
            cash = _trade_cash(r, posted)
            items.append(
                models.Settlement.model_validate(
                    {
                        "trade_id": r.trade_id, "account_id": account_id,
                        "instrument_id": r.instrument_id, "side": r.side,
                        "quantity": r.quantity,
                        "cash": None if cash is None else _money(cash, r.currency),
                        "trade_date": r.trade_date or r.executed_at.astimezone(UTC).date(),
                        "settlement_date": r.settlement_date, "settles_at": r.settles_at,
                        "cycle": r.settlement_cycle, "basis": r.settlement_basis,
                        "holidays_considered": r.holidays_considered, "status": state,
                        "price_source": r.price_source,
                        "sharing_notice": sharing.notice([r.price_source]),
                        "simulated": r.simulated,
                    }
                )
            )  # fmt: skip
        return models.SettlementPage(
            items=items, next_cursor=page[-1][0].trade_id if len(rows) > limit else None,
            price_sources=sharing.sources(i.price_source for i in items),
            sharing_notice=sharing.notice(i.price_source for i in items),
        )  # fmt: skip

    # -- venue statements ---------------------------------------------------------------

    @staticmethod
    def _may_submit(principal: Principal, account_id: str) -> None:
        if principal.actor_type == "SERVICE":
            if principal.scopes.isdisjoint(STATEMENT_SCOPES):
                raise ApiError.forbidden()
            return
        if not principal.can_access_account(account_id):
            raise ApiError.not_found("Account")

    async def reconcile_statement(
        self, principal: Principal, account_id: str, given: models.VenueStatement, *,
        idempotency_key: str,
    ) -> models.StatementReconciliation:  # fmt: skip
        """Compare the account's books with a statement and keep the finding."""
        self._may_submit(principal, account_id)
        now = self._clock()
        if given.period_end < given.period_start:
            raise ApiError.validation("The period ends before it starts.")
        if given.period_end > now:
            raise ApiError.validation("A statement cannot cover a time that has not come yet.")
        wire = given.to_wire()
        request_hash = sha256_hex(
            {"op": "reconcileVenueStatement", "account_id": account_id, "statement": wire}
        )
        async with self._store.transaction(principal.tenant_id) as tx:
            earlier = await tx.statement_by_key(idempotency_key)
            if earlier is not None:
                if earlier.request_hash != request_hash or earlier.created_by != principal.subject:
                    raise ApiError.idempotency_conflict()
                return earlier.result
            await tx.lock_account(account_id)
            account = await tx.get_account(account_id)
            if account is None:
                # Books that do not exist cannot be compared, and a service's token names
                # no accounts: without this, any ID would get a finding.
                raise ApiError.not_found("Account")
            records = await tx.trades(account_id)
            superseded = {r.supersedes for r in records if r.supersedes}
            counted = sorted(
                (
                    r for r in records
                    if r.trade_id not in superseded
                    and r.venue in (None, given.venue)
                    and r.executed_at <= given.period_end
                ),
                key=lambda r: (r.executed_at, r.ordinal, r.trade_id),
            )  # fmt: skip
            method = book.CostBasis(account.cost_basis_method)
            held: dict[str, Decimal] = {}
            for instrument_id in sorted({r.instrument_id for r in counted}):
                actions = [
                    a
                    for a in (_to_action(r.action) for r in await tx.actions(instrument_id))
                    if a.effective_at <= given.period_end
                ]
                # Every trade of the instrument up to the end of the period, corrections
                # included, so that the replay sees what the books saw.
                mine = [
                    _to_trade(r) for r in records
                    if r.instrument_id == instrument_id and r.executed_at <= given.period_end
                    and r.venue in (None, given.venue)
                ]  # fmt: skip
                quantity = book.replay(mine, method, actions).quantity
                if quantity != 0:
                    held[instrument_id] = quantity
            cash: dict[str, Decimal] | None = None
            if await tx.balances(account_id):
                entries = await tx.all_entries(account_id)
                found = {
                    e.ledger_account.split(":", 1)[1]: _ZERO
                    for e in entries
                    if e.ledger_account.startswith("cash:")
                }
                for e in entries:
                    if not e.ledger_account.startswith("cash:"):
                        continue
                    if (e.effective_at or e.posted_at) > given.period_end:
                        continue
                    sign = 1 if e.direction is models.EntryDirection.DEBIT else -1
                    found[e.amount.currency] += sign * e.amount.amount
                cash = found or None
            in_period = [r for r in counted if r.executed_at >= given.period_start]
            compared = statements.compare(given, statements.Books(in_period, held, cash))
            simulated = (
                given.origin is models.StatementOrigin.SIMULATED
                or account.kind == "PAPER"
                or any(r.simulated for r in in_period)
            )
            result_id = new_id("reconciliation")
            have = {statements.execution_id(r) for r in counted}
            outside_ids, cases, resolved = await self._outside(
                tx, account_id, given, compared, have, result_id, simulated, now
            )
            result = models.StatementReconciliation.model_validate(
                {
                    "statement_reconciliation_id": result_id,
                    "account_id": account_id, "venue": given.venue, "origin": given.origin,
                    "period_start": given.period_start, "period_end": given.period_end,
                    "statement_sha256": sha256_hex(wire),
                    "status": "EXCEPTION" if compared.breaks else "RECONCILED",
                    "compared": compared.compared, "statement_trades": len(given.trades),
                    "ledger_trades": len(in_period), "matched_trades": compared.matched,
                    "breaks": compared.breaks, "external_activity_ids": outside_ids,
                    "reconciled_at": now, "simulated": simulated,
                }
            )  # fmt: skip
            await tx.add_statement(
                StatementRecord(
                    result=result,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    created_by=principal.subject,
                    statement=wire,
                )
            )
            told = [(topics.RECONCILE_EXCEPTION_V1, case) for case in cases]
            told += [(topics.RECONCILE_RESOLVED_V1, case) for case in resolved]
            first = await tx.reserve_sequences(account_id, len(told))
            await tx.add_events(
                [
                    new_event(
                        topic, case, producer=PRODUCER, tenant_id=principal.tenant_id,
                        correlation_id=result_id, sequence=first + n, event_time=now,
                        simulated=simulated,
                    )
                    for n, (topic, case) in enumerate(told)
                ]
            )  # fmt: skip
        return result

    @staticmethod
    async def _outside(
        tx: Tx, account_id: str, given: models.VenueStatement, compared: statements.Comparison,
        have: set[str | None], result_id: str, simulated: bool, now: datetime,
    ) -> tuple[list[str], list[models.ReconciliationCase], list[models.ReconciliationCase]]:  # fmt: skip
        """Record the activity outside the platform that this statement shows, once each,
        and close what an agreeing statement has now cleared. Returns the items this
        statement shows, the cases opened for the new ones and the cases closed."""
        found = statements.outside(given, compared.breaks)
        ids: list[str] = []
        cases: list[models.ReconciliationCase] = []
        resolved: list[models.ReconciliationCase] = []
        for one in found:
            known = await tx.external_by_key(account_id, one.key)
            if known is not None and known.item.status is models.ExternalActivityStatus.OPEN:
                ids.append(known.item.external_activity_id)
                continue
            item_id = known.item.external_activity_id if known else new_id("external_activity")
            case = models.ReconciliationCase.model_validate(
                {
                    "case_id": new_id("reconciliation_case"), "account_id": account_id,
                    "kind": one.case_kind, "status": "OPEN", "external_activity_id": item_id,
                    "detail": one.detail, "opened_at": now,
                }
            )  # fmt: skip
            item = models.ExternalActivity.model_validate(
                {
                    "external_activity_id": item_id, "account_id": account_id,
                    "kind": one.kind, "venue": given.venue, "status": "OPEN",
                    "statement_reconciliation_id": result_id, "case_id": case.case_id,
                    "instrument_id": one.instrument_id,
                    "venue_execution_id": one.venue_execution_id, "side": one.side,
                    "quantity": one.quantity, "price": one.price, "amount": one.amount,
                    "occurred_at": one.occurred_at, "as_of": given.period_end,
                    "detected_at": now, "detail": one.detail, "simulated": simulated,
                }
            )  # fmt: skip
            await tx.add_case(case)
            await tx.put_external(ExternalRecord(item=item, key=one.key))
            ids.append(item_id)
            cases.append(case)

        shown = {one.key for one in found}
        differs = {(b["kind"], b["instrument_id"] or b["field"]) for b in compared.breaks}
        kinds = models.ExternalActivityKind
        for record in await tx.list_external(account_id, status="OPEN", before=None, limit=None):
            item = record.item
            if item.venue != given.venue or record.key in shown:
                continue
            why = "AGREES_AGAIN"
            if item.kind is kinds.TRADE:
                assert item.occurred_at is not None
                cleared = item.venue_execution_id in have
                why = "BOOKED"
                if not cleared and given.period_start <= item.occurred_at <= given.period_end:
                    # This statement covers the trade's time and does not list it: the
                    # statement that did is taken to have been wrong. Without this a
                    # mistyped execution could never be withdrawn.
                    cleared, why = True, "NOT_IN_LATER_STATEMENT"
            elif item.as_of > given.period_end:
                cleared = False
            elif item.kind is kinds.HOLDING_CHANGE:
                cleared = (
                    "POSITIONS" in compared.compared
                    and ("POSITION_DIFFERS", item.instrument_id) not in differs
                )
            else:
                assert item.amount is not None
                cleared = (
                    "CASH" in compared.compared
                    and ("CASH_DIFFERS", item.amount.currency) not in differs
                )
            if cleared:
                await tx.put_external(
                    ExternalRecord(
                        item=item.model_copy(
                            update={
                                "status": models.ExternalActivityStatus.RESOLVED,
                                "resolved_at": now,
                                "resolution": models.ExternalActivityResolution(why),
                                "resolved_by_statement_reconciliation_id": result_id,
                            }
                        ),
                        key=record.key,
                    )
                )
                closed = await tx.resolve_case(item.case_id, now)
                if closed is not None:
                    resolved.append(closed)
        return ids, cases, resolved

    async def external_activity(
        self, principal: Principal, account_id: str, *, status: str | None,
        cursor: str | None, limit: int,
    ) -> models.ExternalActivityPage:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            rows = await tx.list_external(account_id, status=status, before=cursor, limit=limit + 1)
        page = [r.item for r in rows[:limit]]
        return models.ExternalActivityPage(
            items=page, next_cursor=page[-1].external_activity_id if len(rows) > limit else None
        )

    async def statement_reconciliation(
        self, principal: Principal, account_id: str, statement_reconciliation_id: str
    ) -> models.StatementReconciliation:
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            record = await tx.get_statement(statement_reconciliation_id)
        if record is None or record.result.account_id != account_id:
            raise ApiError.not_found("Statement comparison")
        return record.result

    async def statement_reconciliations(
        self, principal: Principal, account_id: str, *, cursor: str | None, limit: int
    ) -> models.StatementReconciliationPage:
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            rows = await tx.list_statements(account_id, before=cursor, limit=limit + 1)
        page = [r.result for r in rows[:limit]]
        return models.StatementReconciliationPage(
            items=page,
            next_cursor=page[-1].statement_reconciliation_id if len(rows) > limit else None,
        )

    # -- conversion rates ---------------------------------------------------------------

    async def record_fx_rate(
        self, principal: Principal, account_id: str, draft: models.FxRateDraft, *,
        idempotency_key: str,
    ) -> models.FxRate:  # fmt: skip
        """Keep a rate into the account's base currency. People only: a rate is a person's
        statement about their own account, and no platform service has a currency feed."""
        if principal.actor_type == "SERVICE":
            raise ApiError.forbidden()
        if not principal.can_access_account(account_id):
            raise ApiError.not_found("Account")
        now = self._clock()
        if draft.rate <= 0:
            raise ApiError.validation("A conversion rate must be greater than zero.")
        if draft.as_of > now:
            raise ApiError.validation("A rate cannot apply from a time that has not come yet.")
        request_hash = sha256_hex(
            {"op": "recordFxRate", "account_id": account_id, "rate": draft.to_wire()}
        )
        async with self._store.transaction(principal.tenant_id) as tx:
            earlier = await tx.fx_by_key(idempotency_key)
            if earlier is not None:
                if earlier.request_hash != request_hash or earlier.created_by != principal.subject:
                    raise ApiError.idempotency_conflict()
                return earlier.rate
            account = await tx.get_account(account_id)
            if account is None:
                raise ApiError.not_found("Account")
            if draft.from_currency == account.base_currency:
                raise ApiError.validation(
                    f"{account.base_currency} is the account's own currency and needs no rate."
                )
            rate = models.FxRate.model_validate(
                {
                    "fx_rate_id": new_id("fx_rate"), "account_id": account_id,
                    "from_currency": draft.from_currency,
                    "to_currency": account.base_currency, "rate": draft.rate,
                    "as_of": draft.as_of, "origin": draft.origin, "recorded_at": now,
                }
            )  # fmt: skip
            await tx.add_fx_rate(
                FxRecord(
                    rate=rate,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    created_by=principal.subject,
                )
            )
        return rate

    async def settlement_currency(
        self, principal: Principal, account_id: str, currency: str
    ) -> models.SettlementCurrency:
        """The currency the account settles in and the rate in force into it. An account that
        was not announced is not found: before that its currency is only that of its first
        trade. Unlike a portfolio, this never falls back to a default."""
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(SETTLEMENT_SCOPES):
            raise ApiError.forbidden()
        async with self._store.transaction(principal.tenant_id) as tx:
            account = await tx.get_account(account_id)
            if account is None or account.kind is None:
                raise ApiError.not_found("Account")
            rates = fx.Rates(await tx.fx_rates(account_id), account.base_currency)
        now = self._clock()
        rate = rates.at(currency, now)
        return models.SettlementCurrency(
            account_id=account_id,
            base_currency=account.base_currency,
            rate=rate,
            rate_stale=rate is not None and now - rate.as_of > fx.STALE_AFTER,
        )

    async def fx_rates(
        self, principal: Principal, account_id: str, *, cursor: str | None, limit: int
    ) -> models.FxRatePage:
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            rows = await tx.fx_rates(account_id, before=cursor, limit=limit + 1)
        page = rows[:limit]
        return models.FxRatePage(
            items=page, next_cursor=page[-1].fx_rate_id if len(rows) > limit else None
        )

    # -- reports ------------------------------------------------------------------------

    async def trade_checkup(
        self, principal: Principal, account_id: str, *, start: datetime | None,
        end: datetime | None, authorization: str,
    ) -> models.TradeCheckup:  # fmt: skip
        """A plain description of the account's imported trades (``checkup.py``). It is about a
        person's own habits, so it is for people: every service is refused."""
        if principal.actor_type == "SERVICE":
            raise ApiError.forbidden()
        self._may_read(principal, account_id)
        if start and end and end <= start:
            raise ApiError.validation("'to' must be after 'from'.")
        now = self._clock()
        by_instrument: dict[str, list[TradeRecord]] = {}
        holdings: list[checkup.Holding] = []
        async with self._store.transaction(principal.tenant_id) as tx:
            account = await tx.get_account(account_id)
            for record in await tx.trades(account_id):
                if record.source_type == "IMPORTED_TRADE":
                    by_instrument.setdefault(record.instrument_id, []).append(record)
            for instrument_id, records in by_instrument.items():
                actions = [_to_action(r.action) for r in await tx.actions(instrument_id)]
                if any(r.settles for r in records):
                    actions = _settlement_actions(
                        await tx.settlement_prices(instrument_id),
                        any(r.margined for r in records), now, charged=False,
                    )  # fmt: skip
                due = [a for a in actions if a.effective_at <= now]
                holdings.append(checkup.Holding(records, due))
        # Asked outside the transaction: a slow answer must not hold a database connection.
        reports: list[models.TcaReport] | None = []
        if holdings:
            reports = (
                await self._charges.of_account(account_id, authorization=authorization)
                if self._charges
                else None
            )
        # A long history takes a second or two of arithmetic, which must not hold up others.
        found = await asyncio.to_thread(
            checkup.check, holdings, reports or [], now=now, start=start, end=end
        )
        absences = [
            {
                "field": f"results.{result['currency']}.charges",
                "reason": Absent.NOT_YET_AVAILABLE if reports is None else Absent.NOT_PROVIDED,
            }
            for result in found.results
            if result["charges"] is None
        ]
        schedules = {
            r.fee_schedule.version: r.fee_schedule for r in reports or [] if r.fee_schedule
        }
        shown = [r for i in found.instruments for r in by_instrument[i]]
        restricted = sharing.sources(r.price_source for r in shown)
        everything = [r for records in by_instrument.values() for r in records]
        return models.TradeCheckup.model_validate(
            {
                "account_id": account_id, "from": start, "to": end,
                "first_trade_at": found.first_trade_at, "last_trade_at": found.last_trade_at,
                "orders": found.orders, "results": found.results, "left_out": found.left_out,
                "minimum_cases": checkup.MINIMUM_CASES,
                "fee_schedules": [schedules[v] for v in sorted(schedules)]
                if any(r["charges"] is not None for r in found.results) else [],
                "method": list(checkup.METHOD), "notice": checkup.NOTICE, "absences": absences,
                "price_sources": restricted, "sharing_notice": sharing.notice(restricted),
                "simulated": any(r.simulated for r in everything) or (
                    account.kind == "PAPER" if account is not None and account.kind
                    else not everything
                ),
            }
        )  # fmt: skip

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
                    # A contract's daily and final settlements are gains and losses too.
                    settled = (
                        _settlement_actions(
                            await tx.settlement_prices(instrument_id),
                            any(t.margined for t in mine), self._clock(),
                            charged=any(
                                t.simulated for t in trades if t.instrument_id == instrument_id
                            ),
                        )
                        if any(t.settles for t in trades if t.instrument_id == instrument_id)
                        else []
                    )  # fmt: skip
                    closures += book.replay(mine, book.CostBasis(method), settled).closures
                table = reports.pnl_table(closures, start, end)
            else:
                entries = await tx.all_entries(account_id)
                build = reports.journal_table if kind == "JOURNAL" else reports.entries_table
                table = build(entries, start, end)
            # What must not be passed on: every row about an instrument whose prices come
            # from a provider that forbids it.
            restricted = reports.price_sources(
                table, {t.instrument_id: t.price_source for t in trades if t.price_source}
            )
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
                    "price_sources": restricted,
                    "sharing_notice": sharing.notice(restricted), "simulated": simulated,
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
