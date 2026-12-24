"""Cost analysis: what each order or imported trade cost, and how it is summarised.

**Input.** Trades and orders arrive as events (`import.trade/v1` from the import service,
`trade.fill/v1` and `order.state/v1` from the order manager). Each is applied at most once.

**Two kinds of subject.**

- *A paper order.* The order gives the intended quantity, its fills give the executed
  quantity, price and recorded fees, and the data service gives the benchmark: the last
  traded price before the order was created, and, for a part that never filled, the last
  traded price before the order was cancelled or expired. With all of these the result is
  the implementation shortfall of ``shortfall.py``. An order that filled nothing stays in
  the analysis: its whole cost is opportunity cost.
- *Imported trades.* A tradebook lists executions, not orders, and carries no charges. The
  rows of one broker order are one subject. Nothing is known about what was intended or
  what the market was doing, so no shortfall is reported; the charges are estimated from a
  published fee schedule (``schedules.py``) and labelled as an estimate.

**Nothing is edited.** An analysis is recalculated whenever something it depends on
arrives: a later fill, the order's final state, a corrected or late trade, another trade on
the same day that changes what counts as intraday. If the result differs, the new analysis
is stored beside the old one and supersedes it (`tca.revised/v1`).

**A figure that cannot be calculated is absent, with its reason.** A missing benchmark is
never estimated. Nothing here says whether an execution was the best available: that needs
the market's quotes at the time, which this service does not have.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import hash_excluding
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event, parse_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, divide
from pydantic import ValidationError

from aadhi_tca import schedules
from aadhi_tca.ports import InstrumentTerms, Market
from aadhi_tca.shortfall import BPS_PLACES, exact, implementation_shortfall, vwap
from aadhi_tca.store import Analysis, ExecutionRecord, OrderRecord, TcaStore, Tx

__all__ = ["DENOMINATOR_POLICY", "MODEL_VERSION", "NOTICE", "READER_SCOPES", "TcaService"]

PRODUCER: Final = "tca"
MODEL_VERSION: Final = "tca-1"
READER_SCOPES: Final = frozenset({"service:research"})
"""Services that may read cost analyses. They change nothing."""
_SOURCES: Final = {
    topics.IMPORT_TRADE_V1.name: "ingress",
    topics.IMPORT_APPLIED_V1.name: "ingress",
    topics.TRADE_FILL_V1.name: "oms",
    topics.ORDER_STATE_V1.name: "oms",
}
_ZERO: Final = Decimal(0)
_TEN_THOUSAND: Final = Decimal(10000)
_SPLIT_PLACES: Final = 12
_FEE_FIELDS: Final = ("brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees", "spread", "slippage", "funding", "fx", "depository")  # fmt: skip
_MARKET_ZONES: Final = {"NSE": ZoneInfo("Asia/Kolkata"), "BSE": ZoneInfo("Asia/Kolkata")}
State = models.OrderState
_NEVER_AT_MARKET: Final = frozenset({State.CREATED, State.APPROVED, State.RISK_REJECTED, State.REJECTED})  # fmt: skip
_ENDED_UNFILLED: Final = frozenset({State.CANCELED, State.EXPIRED})
_SIZE_BANDS: Final = (
    (Decimal(10000), "under 10,000"),
    (Decimal(100000), "10,000 to under 100,000"),
    (Decimal(1000000), "100,000 to under 1,000,000"),
)

DENOMINATOR_POLICY: Final = (
    "Every order that was released to a venue is counted, including orders that filled "
    "partly or not at all; an order refused by risk or by the venue never reached the market "
    "and is not counted. Each imported broker order counts once. Fill rate is executed over "
    "intended quantity and leaves out imported trades, which carry no intended quantity. "
    "Average shortfall is the plain mean over the orders whose shortfall could be measured; "
    "that number of orders is given beside it. Orders are grouped only with orders of the "
    "same venue, instrument class, side, product, currency and size band."
)
NOTICE: Final = (
    "This is a record of what trading cost. It is not a best-execution assessment: it does "
    "not show whether a better price was available at the time, because that needs the "
    "market's quotes at the moment of each trade. Charges marked as estimates are worked "
    "out from the broker's published rates and have not been confirmed by the account "
    "owner; the broker's contract note is the authority. Past costs do not predict future "
    "costs or results."
)
A_NO_ORDER: Final = (
    "The source lists executions, not orders: the quantity intended is taken to be the "
    "quantity executed, so no shortfall can be measured."
)
A_INTRADAY: Final = (
    "Quantity bought and sold in the same instrument on the same trading day is treated as "
    "intraday and the rest as delivery; the file does not say which product was used."
)
A_ARRIVAL: Final = (
    "The benchmark is the last traded price in the last complete minute before the order "
    "was created."
)
A_HORIZON: Final = (
    "For the part that did not fill, the horizon ends when the order was cancelled or expired."
)
A_OVERFILLED: Final = (
    "The fills add up to more than the order's quantity, so the order's quantity is not used "
    "and no shortfall is reported."
)
A_FILLS_ONLY: Final = "Fills were received for an order whose details have not arrived yet."


def _money(amount: Decimal, currency: str) -> models.Money:
    return models.Money(amount=amount, currency=currency)


def _bps(cost: Decimal, base: Decimal) -> Decimal | None:
    if base <= 0:
        return None
    return divide(cost * _TEN_THOUSAND, base, BPS_PLACES, Rounding.HALF_EVEN)


def _trade_day(moment: datetime, venue: str) -> date:
    return moment.astimezone(_MARKET_ZONES.get(venue, UTC)).date()


def _size_band(value: Decimal | None) -> str:
    if value is None or value <= 0:
        return "size unknown"
    for limit, name in _SIZE_BANDS:
        if value < limit:
            return name
    return "1,000,000 or more"


def _schedule_ref(schedule: schedules.EquitySchedule) -> models.FeeScheduleRef:
    return models.FeeScheduleRef.model_validate(
        {
            "version": schedule.version, "basis": schedule.basis,
            "source_url": schedule.source_url, "retrieved_on": schedule.retrieved_on,
            "description": schedule.description,
        }
    )  # fmt: skip


def _a_schedule(schedule: schedules.EquitySchedule) -> str:
    origin = (
        f"read from {schedule.source_url} on {schedule.retrieved_on}"
        if schedule.basis == "SOURCED"
        else "placeholder rates"
    )
    return (
        f"The source carries no charges. They are estimated from fee schedule "
        f"{schedule.version} ({origin}), at those rates whatever the trade date. The rates "
        "have not been confirmed by the account owner; the contract note is the authority."
    )


@dataclass(frozen=True, slots=True)
class _Unit:
    """What is recalculated together: one order, or one instrument-day of imported trades."""

    account_id: str
    order_id: str | None = None
    instrument_id: str | None = None
    trade_day: date | None = None


@dataclass(slots=True)
class _Draft:
    subject_id: str
    cohort: str
    fields: dict[str, Any]
    members: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Counts:
    applied: int = 0
    duplicates: int = 0
    skipped: int = 0
    calculated: int = 0
    revised: int = 0


class TcaService:
    def __init__(
        self,
        store: TcaStore,
        market: Market,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._market = market
        self._clock = clock

    # -- who may read -------------------------------------------------------------------

    @staticmethod
    def _may_read(principal: Principal, account_id: str) -> None:
        """A person reads the accounts in their token; a reading service any account of the
        tenant in its token. Anyone else is told it does not exist."""
        if principal.actor_type == "SERVICE":
            if principal.scopes.isdisjoint(READER_SCOPES):
                raise ApiError.forbidden()
            return
        if not principal.can_access_account(account_id):
            raise ApiError.not_found("Account")

    # -- taking events ------------------------------------------------------------------

    async def apply_events(
        self, principal: Principal, batch: models.TcaEventBatch, *, authorization: str
    ) -> models.TcaEventResult:
        if principal.actor_type != "SERVICE":
            raise ApiError.forbidden("Only a platform service delivers events.")
        for envelope in batch.events:
            owner = _SOURCES.get(envelope.event_type)
            if owner is None:
                raise ApiError.validation(
                    f"Cost analysis does not take {envelope.event_type} events."
                )
            if f"service:{owner}" not in principal.scopes or envelope.producer != owner:
                raise ApiError.forbidden(
                    f"{envelope.event_type} is delivered by the {owner} service."
                )
            if envelope.tenant_id != principal.tenant_id:
                raise ApiError.forbidden("An event belongs to a different workspace.")
        delivered = [(e, self._parse(e)) for e in batch.events]
        accounts = sorted({self._account_of(p) for _, p in delivered})

        # Read first, then ask the data service, then write: a slow lookup must not hold
        # database locks. Events that could not be analysed earlier are tried again now.
        async with self._store.transaction(principal.tenant_id) as tx:
            seen = {e.event_id for e, _ in delivered}
            waiting = [e for e in await tx.waiting(accounts) if e.event_id not in seen]
            items = [(e, self._parse(e)) for e in waiting] + delivered
            stored = {
                p.order_id: await tx.get_order(p.order_id)
                for _, p in items
                if isinstance(p, models.Order)
            }
        wanted = {p.instrument_id for _, p in items if isinstance(p, models.ImportedTrade | models.Fill)}  # fmt: skip
        wanted |= {p.intent.instrument_id for _, p in items if isinstance(p, models.Order)}
        terms = await self._market.terms(wanted, authorization=authorization) if wanted else {}
        prices: dict[tuple[str, str], Decimal | None] = {}
        for _, payload in items:
            if not isinstance(payload, models.Order) or payload.state in _NEVER_AT_MARKET:
                continue
            known = stored.get(payload.order_id)
            instrument_id = payload.intent.instrument_id
            if known is None or known.reference_price is None:
                prices[payload.order_id, "reference"] = await self._market.last_price_before(
                    instrument_id, payload.created_at, authorization=authorization
                )
            if payload.state in _ENDED_UNFILLED and payload.remaining_quantity > 0:
                prices[payload.order_id, "horizon"] = await self._market.last_price_before(
                    instrument_id, payload.updated_at, authorization=authorization
                )

        counts = _Counts()
        now = self._clock()
        by_account: dict[str, list[tuple[models.EventEnvelope, ContractModel]]] = {}
        for envelope, payload in items:
            by_account.setdefault(self._account_of(payload), []).append((envelope, payload))
        async with self._store.transaction(principal.tenant_id) as tx:
            for account_id in sorted(by_account):
                await tx.lock_account(account_id)
                await self._apply_account(
                    tx, principal.tenant_id, account_id, by_account[account_id], terms, prices,
                    counts, now, retried={e.event_id for e in waiting},
                )  # fmt: skip
        return models.TcaEventResult(
            received=len(batch.events), applied=counts.applied, duplicates=counts.duplicates,
            skipped=counts.skipped, calculated=counts.calculated, revised=counts.revised,
        )  # fmt: skip

    @staticmethod
    def _parse(envelope: models.EventEnvelope) -> ContractModel:
        try:
            _, payload = parse_event(envelope.to_wire())
        except (ValueError, ValidationError):
            raise ApiError.validation(
                f"Event {envelope.event_id} does not match its schema."
            ) from None
        return payload

    @staticmethod
    def _account_of(payload: ContractModel) -> str:
        return str(getattr(payload, "account_id", ""))

    async def _apply_account(
        self, tx: Tx, tenant_id: str, account_id: str,
        items: list[tuple[models.EventEnvelope, ContractModel]],
        terms: dict[str, InstrumentTerms], prices: dict[tuple[str, str], Decimal | None],
        counts: _Counts, now: datetime, *, retried: set[str],
    ) -> None:  # fmt: skip
        done = await tx.inbox_known([e.event_id for e, _ in items])
        units: dict[_Unit, models.EventEnvelope] = {}
        handled: list[tuple[str, str, str]] = []
        first_time: set[str] = set()
        for envelope, payload in items:
            if envelope.event_id in done or envelope.event_id in first_time:
                counts.duplicates += envelope.event_id not in retried
                continue
            if isinstance(payload, models.ImportedTrade):
                touched = await self._take_import(tx, envelope, payload, terms)
            elif isinstance(payload, models.Fill):
                touched = await self._take_fill(tx, envelope, payload, terms)
            elif isinstance(payload, models.Order):
                touched = await self._take_order(tx, payload, terms, prices)
            else:
                touched = []  # import.applied/v1 says a file is complete; nothing to analyse
            if touched is None:
                # Counted once, when it was delivered; a later retry that still fails is not
                # reported again.
                counts.skipped += envelope.event_id not in retried
                await tx.waiting_add(account_id, envelope)
                continue
            first_time.add(envelope.event_id)
            handled.append((envelope.event_id, envelope.event_type, account_id))
            counts.applied += 1
            for unit in touched:
                units[unit] = envelope
        await tx.inbox_add(handled)

        written: list[tuple[models.TcaReport, bool, models.EventEnvelope]] = []
        for unit, cause in units.items():
            if unit.order_id is not None:
                draft = await self._order_draft(tx, unit.order_id)
                drafts = [draft] if draft else []
            else:
                assert unit.instrument_id is not None and unit.trade_day is not None
                before = await tx.current_subjects_of_day(
                    account_id, unit.instrument_id, unit.trade_day
                )
                drafts = await self._day_drafts(tx, account_id, unit.instrument_id, unit.trade_day)
                for subject_id in before - {d.subject_id for d in drafts}:
                    await tx.retire_analysis(subject_id)  # its trades were all replaced
            for draft in drafts:
                if draft.members:
                    await tx.set_subject(draft.members, draft.subject_id)
                report = models.TcaReport.model_validate(
                    draft.fields
                    | {"tca_id": new_id("tca"), "subject_id": draft.subject_id,
                       "calculated_at": now, "model_version": MODEL_VERSION}
                )  # fmt: skip
                # An analysis with no restricted source has the digest it had before these
                # two fields existed, so nothing is revised for a field that says nothing.
                unmarked = () if report.price_source else ("price_source", "sharing_notice")
                digest = hash_excluding(
                    report.to_wire(), "tca_id", "calculated_at", "supersedes_tca_id", *unmarked
                )
                current = await tx.current_analysis(draft.subject_id)
                if current is not None and current.digest == digest:
                    continue
                if current is not None:
                    report = report.model_copy(update={"supersedes_tca_id": current.report.tca_id})
                await tx.insert_analysis(
                    Analysis(report=report, digest=digest, cohort=draft.cohort)
                )
                written.append((report, current is not None, cause))
        if not written:
            return
        first = await tx.reserve_sequences(account_id, len(written))
        await tx.add_events(
            [
                new_event(
                    topics.TCA_REVISED_V1 if revised else topics.TCA_CALCULATED_V1,
                    report, producer=PRODUCER, tenant_id=tenant_id,
                    correlation_id=cause.correlation_id, causation_id=cause.event_id,
                    sequence=first + n, event_time=now,
                )
                for n, (report, revised, cause) in enumerate(written)
            ]
        )  # fmt: skip
        counts.revised += sum(1 for _, revised, _ in written if revised)
        counts.calculated += sum(1 for _, revised, _ in written if not revised)

    async def _take_import(
        self, tx: Tx, envelope: models.EventEnvelope, t: models.ImportedTrade,
        terms: dict[str, InstrumentTerms],
    ) -> list[_Unit] | None:  # fmt: skip
        found = terms.get(t.instrument_id)
        if found is None or found.currency != t.price.currency or t.quantity <= 0 or t.price.amount < 0:  # fmt: skip
            return None
        known = await tx.get_executions([t.trade_id, *([t.supersedes] if t.supersedes else [])])
        if t.trade_id in known:
            return []
        old = known.get(t.supersedes) if t.supersedes else None
        if t.supersedes and (old is None or not old.imported or old.account_id != t.account_id):
            return None
        record = ExecutionRecord(
            trade_id=t.trade_id, account_id=t.account_id, instrument_id=t.instrument_id,
            side=t.side, quantity=t.quantity, price=t.price.amount, currency=t.price.currency,
            multiplier=found.multiplier, venue=found.venue, asset_class=found.asset_class,
            executed_at=t.executed_at, trade_day=_trade_day(t.executed_at, found.venue),
            imported=True, group_key=t.broker_order_id or t.trade_id, supersedes=t.supersedes,
            simulated=envelope.simulated, source_confidence=t.source_confidence,
            ordinal=t.source_row, price_source=found.price_source,
        )  # fmt: skip
        if old is not None and (old.instrument_id, old.trade_day, old.side, old.group_key) == (
            record.instrument_id, record.trade_day, record.side, record.group_key
        ):  # fmt: skip
            # A correction within the same broker order stays the same subject, so the new
            # analysis supersedes the old one and the old trade ID still leads to it.
            record = record.model_copy(update={"subject_id": old.subject_id})
        await tx.insert_executions([record])
        units = [_Unit(t.account_id, instrument_id=t.instrument_id, trade_day=record.trade_day)]
        if old is not None:
            await tx.mark_superseded(old.trade_id, t.trade_id)
            units.append(_Unit(t.account_id, instrument_id=old.instrument_id, trade_day=old.trade_day))  # fmt: skip
        return units

    async def _take_fill(
        self, tx: Tx, envelope: models.EventEnvelope, f: models.Fill,
        terms: dict[str, InstrumentTerms],
    ) -> list[_Unit] | None:  # fmt: skip
        found = terms.get(f.instrument_id)
        if found is None or found.currency != f.price.currency or f.quantity <= 0 or f.price.amount < 0:  # fmt: skip
            return None
        fees = {
            name: amount
            for name in _FEE_FIELDS
            if (amount := getattr(f.fees, name, None)) is not None and amount != 0
        }
        if not fees and f.fees.total != 0:
            fees = {"total": f.fees.total}
        if fees and f.fees.currency != f.price.currency:
            return None  # no conversion rate was recorded, so the cost cannot be stated
        if f.fill_id in await tx.get_executions([f.fill_id]):
            return []
        confidence = models.SourceConfidence.SYNTHETIC if f.simulated else models.SourceConfidence.VENUE_REPORTED  # fmt: skip
        record = ExecutionRecord(
            trade_id=f.fill_id, account_id=f.account_id, instrument_id=f.instrument_id,
            side=f.side, quantity=f.quantity, price=f.price.amount, currency=f.price.currency,
            multiplier=found.multiplier, venue=found.venue, asset_class=found.asset_class,
            executed_at=f.executed_at, trade_day=_trade_day(f.executed_at, found.venue),
            imported=False, group_key=f.order_id, order_id=f.order_id, fees=fees,
            fee_schedule_version=f.fees.fee_schedule_version,
            simulated=f.simulated or envelope.simulated, source_confidence=confidence,
            price_source=found.price_source,
        )  # fmt: skip
        await tx.insert_executions([record])
        return [_Unit(f.account_id, order_id=f.order_id)]

    @staticmethod
    async def _take_order(
        tx: Tx, order: models.Order, terms: dict[str, InstrumentTerms],
        prices: dict[tuple[str, str], Decimal | None],
    ) -> list[_Unit] | None:  # fmt: skip
        found = terms.get(order.intent.instrument_id)
        if found is None:
            return None
        known = await tx.get_order(order.order_id)
        if known is not None and known.order.state_sequence >= order.state_sequence:
            return []  # an older state delivered late
        reference = (known.reference_price if known else None) or prices.get((order.order_id, "reference"))  # fmt: skip
        await tx.put_order(
            OrderRecord(
                order=order.model_copy(update={"fills": None}), multiplier=found.multiplier,
                venue=found.venue, asset_class=found.asset_class, currency=found.currency,
                reference_price=reference,
                horizon_price=prices.get((order.order_id, "horizon")),
                price_source=found.price_source,
            )
        )  # fmt: skip
        return [_Unit(order.account_id, order_id=order.order_id)]

    # -- calculating --------------------------------------------------------------------

    async def _order_draft(self, tx: Tx, order_id: str) -> _Draft | None:
        record = await tx.get_order(order_id)
        fills = sorted(await tx.executions_of_order(order_id), key=lambda e: (e.executed_at, e.trade_id))  # fmt: skip
        if record is None and not fills:
            return None
        if record is not None and record.order.state in _NEVER_AT_MARKET and not fills:
            return None
        with exact():
            executed = sum((f.quantity for f in fills), _ZERO)
            fill_value = sum((f.quantity * f.price for f in fills), _ZERO)
            costs: dict[str, Decimal] = {}
            for f in fills:
                for name, amount in (f.fees or {}).items():
                    costs[name] = costs.get(name, _ZERO) + amount
            total_cost = sum(costs.values(), _ZERO)
        costs.pop("total", None)
        assumptions: list[str] = []
        if record is not None:
            order = record.order
            side, instrument_id, account_id = order.intent.side, order.intent.instrument_id, order.account_id  # fmt: skip
            multiplier, venue, asset_class, currency = record.multiplier, record.venue, record.asset_class, record.currency  # fmt: skip
            intended: Decimal | None = order.intent.quantity
            ended = order.state in _ENDED_UNFILLED
            horizon = record.horizon_price if ended else None
            reference = record.reference_price
            simulated = order.simulated or any(f.simulated for f in fills)
            product = order.mode.value
            assumptions.append(A_ARRIVAL)
            if intended is not None and executed < intended and ended:
                assumptions.append(A_HORIZON)
            if executed > order.intent.quantity:
                # More was filled than was ordered. The record is wrong somewhere, so the
                # order's quantity is not used and no shortfall is reported.
                intended = None
                assumptions.append(A_OVERFILLED)
        else:
            first = fills[0]
            side, instrument_id, account_id = first.side, first.instrument_id, first.account_id
            multiplier, venue, asset_class, currency = first.multiplier, first.venue, first.asset_class, first.currency  # fmt: skip
            intended, horizon, reference = None, None, None
            simulated = any(f.simulated for f in fills)
            product = "PAPER" if simulated else "ORDER"
            assumptions.append(A_FILLS_ONLY)
        source = next(
            (s for s in [record.price_source if record else None, *(f.price_source for f in fills)] if s),
            None,
        )  # fmt: skip
        result = implementation_shortfall(
            side=side.value, intended=intended, executed=executed, fill_value=fill_value,
            reference=reference, horizon=horizon, multiplier=multiplier,
            explicit_costs=total_cost,
        )  # fmt: skip
        with exact():
            turnover = fill_value * multiplier
            size = intended * reference * multiplier if intended and reference else turnover
        confidence = models.SourceConfidence.SYNTHETIC if simulated else models.SourceConfidence.VENUE_REPORTED  # fmt: skip
        fields: dict[str, Any] = {
            "account_id": account_id, "instrument_id": instrument_id,
            "stage": "EXECUTION_OBSERVED", "coverage": result.coverage, "side": side,
            "intended_quantity": intended if intended is not None else executed,
            "executed_quantity": executed,
            "fill_vwap": vwap([(f.quantity, f.price) for f in fills]),
            "reference_price": reference,
            "reference_kind": "ARRIVAL_LAST" if reference is not None else "NONE",
            "horizon_price": horizon,
            "arrival_slippage": _opt_money(result.arrival_slippage, currency),
            "opportunity_cost": _opt_money(result.opportunity_cost, currency),
            "explicit_costs": {"currency": currency, **costs, "total": total_cost},
            "cost_source": "RECORDED", "fee_schedule": None,
            "turnover": _money(turnover, currency),
            "explicit_cost_bps": _bps(total_cost, turnover),
            "intraday_quantity": None,
            "first_executed_at": fills[0].executed_at if fills else None,
            "source_confidence": confidence, "assumptions": assumptions,
            "implementation_shortfall": _opt_money(result.total, currency),
            "implementation_shortfall_bps": result.bps,
            "absences": [{"field": name, "reason": reason} for name, reason in result.absences],
            "price_source": source, "sharing_notice": sharing.notice([source]),
            "simulated": simulated,
        }  # fmt: skip
        cohort = f"{venue} {asset_class} {side.value} {product} {currency} {_size_band(size)}"
        return _Draft(subject_id=order_id, cohort=cohort, fields=fields)

    async def _day_drafts(
        self, tx: Tx, account_id: str, instrument_id: str, trade_day: date
    ) -> list[_Draft]:
        everything = await tx.executions_of_day(account_id, instrument_id, trade_day)
        trades = sorted(
            (e for e in everything if e.superseded_by is None),
            key=lambda e: (e.executed_at, e.ordinal, e.trade_id),
        )
        if not trades:
            return []
        groups: dict[tuple[str, str], list[ExecutionRecord]] = {}
        for trade in trades:
            groups.setdefault((trade.group_key, trade.side.value), []).append(trade)
        with exact():
            bought = sum((t.quantity for t in trades if t.side.value == "BUY"), _ZERO)
            sold = sum((t.quantity for t in trades if t.side.value == "SELL"), _ZERO)
        intraday = min(bought, sold)
        first = trades[0]
        schedule = schedules.schedule_for(
            imported=True, venue=first.venue, asset_class=first.asset_class,
            currency=first.currency,
        )  # fmt: skip
        # The depository charge is levied once per security per day when any of it is sold
        # from holdings. It is put on the first sell order of the day.
        depository_group = next((k for k in groups if k[1] == "SELL"), None) if sold > intraday else None  # fmt: skip
        drafts: list[_Draft] = []
        for key, members in groups.items():
            side = members[0].side
            side_total = bought if side.value == "BUY" else sold
            with exact():
                quantity = sum((m.quantity for m in members), _ZERO)
                value = sum((m.quantity * m.price for m in members), _ZERO)
                turnover = value * first.multiplier
            intraday_turnover = divide(turnover * intraday, side_total, _SPLIT_PLACES, Rounding.HALF_EVEN)  # fmt: skip
            intraday_quantity = divide(quantity * intraday, side_total, _SPLIT_PLACES, Rounding.HALF_EVEN)  # fmt: skip
            assumptions = [A_NO_ORDER]
            absences = [
                {"field": name, "reason": "NOT_PROVIDED"}
                for name in ("reference_price", "arrival_slippage", "opportunity_cost", "implementation_shortfall")
            ]  # fmt: skip
            if schedule is not None:
                parts = schedule.estimate(
                    side=side.value, venue=first.venue,
                    delivery_turnover=turnover - intraday_turnover,
                    intraday_turnover=intraday_turnover, depository_sale=key == depository_group,
                )  # fmt: skip
                total = sum(parts.values(), _ZERO)
                costs: dict[str, Any] = {
                    "currency": first.currency, **parts, "total": total,
                    "fee_schedule_version": schedule.version,
                }  # fmt: skip
                assumptions += [_a_schedule(schedule), A_INTRADAY]
                cost_bps = _bps(total, turnover)
                product = "INTRADAY" if intraday_quantity == quantity else "DELIVERY" if intraday_quantity == 0 else "MIXED"  # fmt: skip
            else:
                costs = {"currency": first.currency, "total": _ZERO}
                absences.append({"field": "explicit_costs", "reason": "NOT_PROVIDED"})
                cost_bps, product = None, "UNKNOWN"
            subject_id = next((m.subject_id for m in members if m.subject_id), None) or members[0].trade_id  # fmt: skip
            fields: dict[str, Any] = {
                "account_id": account_id, "instrument_id": instrument_id,
                "stage": "EXECUTION_OBSERVED", "coverage": "FILL_ONLY", "side": side,
                "intended_quantity": quantity, "executed_quantity": quantity,
                "fill_vwap": vwap([(m.quantity, m.price) for m in members]),
                "reference_price": None, "reference_kind": "NONE", "horizon_price": None,
                "arrival_slippage": None, "opportunity_cost": None, "explicit_costs": costs,
                "cost_source": "SCHEDULE_ESTIMATE" if schedule else "NONE",
                "fee_schedule": _schedule_ref(schedule) if schedule else None,
                "turnover": _money(turnover, first.currency), "explicit_cost_bps": cost_bps,
                "intraday_quantity": (intraday_quantity.normalize() + _ZERO) if schedule else None,
                "first_executed_at": members[0].executed_at,
                "source_confidence": min(
                    (m.source_confidence for m in members),
                    key=lambda c: list(models.SourceConfidence).index(c),
                ),
                "assumptions": assumptions, "implementation_shortfall": None,
                "implementation_shortfall_bps": None, "absences": absences,
                "price_source": (source := next((m.price_source for m in members if m.price_source), None)),
                "sharing_notice": sharing.notice([source]),
                "simulated": any(m.simulated for m in members),
            }  # fmt: skip
            cohort = f"{first.venue} {first.asset_class} {side.value} {product} {first.currency} {_size_band(turnover)}"  # fmt: skip
            drafts.append(
                _Draft(subject_id=subject_id, cohort=cohort, fields=fields,
                       members=[m.trade_id for m in members if m.subject_id != subject_id])
            )  # fmt: skip
        return drafts

    # -- reading ------------------------------------------------------------------------

    async def order_tca(self, principal: Principal, subject_id: str) -> models.TcaReport:
        """By order ID, or by the ID of any imported trade of the broker order."""
        async with self._store.transaction(principal.tenant_id) as tx:
            analysis = await tx.current_analysis(subject_id)
            if analysis is None:
                execution = (await tx.get_executions([subject_id])).get(subject_id)
                if execution is not None and execution.subject_id:
                    analysis = await tx.current_analysis(execution.subject_id)
        if analysis is None:
            raise ApiError.not_found("Cost analysis")
        try:
            self._may_read(principal, analysis.report.account_id)
        except ApiError as error:
            if error.status == 404:
                raise ApiError.not_found("Cost analysis") from None
            raise
        return analysis.report

    async def list_tca(
        self, principal: Principal, account_id: str, *, start: datetime | None,
        end: datetime | None, cursor: str | None, limit: int,
    ) -> models.TcaReportPage:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            analyses = await tx.list_current(account_id, start, end)
        if cursor is not None:
            ids = [a.report.tca_id for a in analyses]
            if cursor not in ids:
                raise ApiError.validation("The cursor is not valid.")
            analyses = analyses[ids.index(cursor) + 1 :]
        page = analyses[:limit]
        return models.TcaReportPage(
            items=[a.report for a in page],
            next_cursor=page[-1].report.tca_id if len(analyses) > limit else None,
        )

    async def summary(
        self, principal: Principal, account_id: str, *, start: datetime | None,
        end: datetime | None,
    ) -> models.TcaSummary:  # fmt: skip
        self._may_read(principal, account_id)
        async with self._store.transaction(principal.tenant_id) as tx:
            analyses = await tx.list_current(account_id, start, end)
        by_cohort: dict[str, list[models.TcaReport]] = {}
        by_currency: dict[str, list[models.TcaReport]] = {}
        refs: dict[str, models.FeeScheduleRef] = {}
        for analysis in analyses:
            report = analysis.report
            by_cohort.setdefault(analysis.cohort, []).append(report)
            by_currency.setdefault(report.explicit_costs.currency, []).append(report)
            if report.fee_schedule is not None:
                refs[report.fee_schedule.version] = report.fee_schedule
        return models.TcaSummary.model_validate(
            {
                "account_id": account_id, "from": start, "to": end,
                "cohorts": [_cohort(name, by_cohort[name]) for name in sorted(by_cohort)],
                "denominator_policy": DENOMINATOR_POLICY, "orders": len(analyses),
                "totals": [_total(c, by_currency[c]) for c in sorted(by_currency)],
                "fee_schedules": [refs[v] for v in sorted(refs)], "notice": NOTICE,
                "price_sources": sharing.sources(a.report.price_source for a in analyses),
                "sharing_notice": sharing.notice(a.report.price_source for a in analyses),
                # With nothing to show there is nothing real to label; say simulated, the
                # safer of the two.
                "simulated": any(a.report.simulated for a in analyses) or not analyses,
            }
        )  # fmt: skip


def _opt_money(amount: Decimal | None, currency: str) -> models.Money | None:
    return None if amount is None else _money(amount, currency)


def _costed(reports: Sequence[models.TcaReport]) -> list[models.TcaReport]:
    """Reports whose explicit costs are known (recorded or estimated)."""
    return [r for r in reports if r.cost_source != models.CostSource.NONE]


def _cohort(name: str, reports: Sequence[models.TcaReport]) -> dict[str, Any]:
    currency = reports[0].explicit_costs.currency
    costed = _costed(reports)
    measured = [r.implementation_shortfall_bps for r in reports if r.implementation_shortfall_bps is not None]  # fmt: skip
    with_intent = [r for r in reports if r.coverage != models.TcaCoverage.FILL_ONLY]
    with exact():
        turnover = sum((r.turnover.amount for r in reports if r.turnover), _ZERO)
        costed_turnover = sum((r.turnover.amount for r in costed if r.turnover), _ZERO)
        cost = sum((r.explicit_costs.total for r in costed), _ZERO)
        intended = sum((r.intended_quantity for r in with_intent), _ZERO)
        executed = sum((r.executed_quantity for r in with_intent), _ZERO)
        shortfall = sum(measured, _ZERO)
    return {
        "cohort": name, "orders": len(reports),
        "fill_rate": divide(executed, intended, 6, Rounding.HALF_EVEN) if intended > 0 else None,
        "turnover": _money(turnover, currency),
        "explicit_cost_bps": _bps(cost, costed_turnover) if costed else None,
        "orders_with_shortfall": len(measured),
        "orders_without_costs": len(reports) - len(costed),
        "average_shortfall_bps": divide(shortfall, len(measured), BPS_PLACES, Rounding.HALF_EVEN) if measured else None,
        "total_explicit_costs": _money(cost, currency),
    }  # fmt: skip


def _total(currency: str, reports: Sequence[models.TcaReport]) -> dict[str, Any]:
    costed = _costed(reports)
    parts: dict[str, Decimal] = {}
    with exact():
        for report in costed:
            for name in _FEE_FIELDS:
                amount = getattr(report.explicit_costs, name)
                if amount is not None:
                    parts[name] = parts.get(name, _ZERO) + amount
        turnover = sum((r.turnover.amount for r in reports if r.turnover), _ZERO)
        costed_turnover = sum((r.turnover.amount for r in costed if r.turnover), _ZERO)
        cost = sum((r.explicit_costs.total for r in costed), _ZERO)
        estimated = sum(
            (r.explicit_costs.total for r in costed if r.cost_source == models.CostSource.SCHEDULE_ESTIMATE),
            _ZERO,
        )  # fmt: skip
    return {
        "currency": currency, "turnover": turnover,
        "explicit_costs": {"currency": currency, **parts, "total": cost},
        "explicit_cost_bps": _bps(cost, costed_turnover) if costed else None,
        "estimated_costs": estimated,
        "orders_without_costs": len(reports) - len(costed),
    }  # fmt: skip
