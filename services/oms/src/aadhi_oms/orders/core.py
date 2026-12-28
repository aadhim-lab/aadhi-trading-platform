"""The order manager: one order from request to its end.

    CREATED --risk says no--> RISK_REJECTED
       |
       +--risk approves, decision signed--> APPROVED --recheck--> SUBMITTING --> venue
                                                                      |
                 ACKNOWLEDGED / WORKING / PARTIALLY_FILLED  <---------+----timeout--> UNKNOWN
                    |            |              |                                        |
                 FILLED      CANCELED       EXPIRED / REJECTED          found at venue or proven absent

Rules this module keeps:

- No order goes to the venue without an approval from the risk service whose signed record
  exists, and without the recheck just before sending. If risk or the record cannot answer,
  the order is refused.
- The order is stored as SUBMITTING before the venue is called. If the answer is lost the
  order is UNKNOWN: its reservation stays locked, and it is resolved by asking the venue,
  never by sending it again.
- A fill counts once per venue execution ID, however often it is delivered.
- Whatever must still be told to risk or the Passport is written in the same transaction
  as the change it reports (``follow_ups``) and delivered in order, again and again until
  it is accepted.
- The only venue is the simulated one, and every order, fill and event says so.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_adapter_paper.venue import VENUE, PaperVenue
from aadhi_contracts import models
from aadhi_sdk import canonical, safety, sharing
from aadhi_sdk.auth import Principal, TokenVerifier
from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step
from psycopg.types.json import Jsonb

from aadhi_oms import pricing
from aadhi_oms.orders.followups import tell_risk_first
from aadhi_oms.orders.leader import Leadership
from aadhi_oms.orders.ports import MarketPort, PassportPort, Refused, RiskPort, Unavailable

__all__ = ["FINAL", "MANUAL_STRATEGY", "Oms", "Origin", "order_model"]

log = logging.getLogger("aadhi.oms")
R = models.Role

FINAL: Final = frozenset({"FILLED", "CANCELED", "REJECTED", "EXPIRED", "RISK_REJECTED"})
AT_VENUE: Final = frozenset({"ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED", "CANCEL_PENDING", "REPLACE_PENDING"})  # fmt: skip
MANUAL_STRATEGY: Final = "manual-order@1"
TRADERS: Final = frozenset({R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TRADER_OPERATOR, R.TENANT_ADMIN})  # fmt: skip
OVERSEERS: Final = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER, R.COMPLIANCE_OFFICER})
_ZERO = Decimal(0)

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Origin:
    """Who an automated order comes from. Given only by code inside this service (the bot
    runtime); nothing in the public order API can set it. Risk checks the mandate."""

    source: str  # "BOT" or "REBALANCE"
    bot_id: str
    strategy_version_id: str
    mandate_id: str

    def __post_init__(self) -> None:
        if self.source not in ("BOT", "REBALANCE"):
            raise ValueError("an origin is for a bot or a rebalance")
        if not (self.bot_id and self.strategy_version_id and self.mandate_id):
            raise ValueError("an automated order names its bot, strategy version and mandate")


def _notice(row: Row) -> str | None:
    """The line that must stay with the order's figures, or None when they are open."""
    sources = row.get("price_sources") or []
    return sharing.record_notice([{"price_sources": sources}]) if sources else None


def order_model(row: Row, fills: list[Row]) -> models.Order:
    filled, quantity = Decimal(row["filled_quantity"]), Decimal(row["quantity"])
    average = None
    if filled > 0 and row["currency"]:
        step = Decimal(1).scaleb(-(currency_exponent(row["currency"]) + 4))
        amount = quantize_to_step(Decimal(row["filled_value"]) / filled, step, Rounding.HALF_EVEN)
        average = {"amount": amount, "currency": row["currency"]}
    return models.Order.model_validate(
        {
            "order_id": row["order_id"],
            "account_id": row["account_id"],
            "intent": row["intent"],
            "state": row["state"],
            "reason_codes": row["reason_codes"],
            "risk_decision_id": row["risk_decision_id"],
            "filled_quantity": filled,
            "remaining_quantity": _ZERO if row["state"] in FINAL else quantity - filled,
            "average_fill_price": average,
            "venue": row["venue"],
            "venue_order_id": row["venue_order_id"],
            "fills": [f["fill"] for f in fills],
            "sharing_notice": _notice(row),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "state_sequence": row["state_sequence"],
            "mode": "PAPER",
            "simulated": True,
        }
    )


class Oms:
    """Shared state and the order logic. Anything not configured is absent, and what needs
    it refuses."""

    def __init__(
        self,
        *,
        database: Database | None,
        venue: PaperVenue | None,
        risk: RiskPort | None,
        passport: PassportPort | None,
        verifier: TokenVerifier | None,
        clock: Callable[[], datetime] | None = None,
        intent_ttl: timedelta = timedelta(seconds=60),
        market: MarketPort | None = None,
        leader: Leadership | None = None,
    ) -> None:
        self.database, self.venue, self.risk, self.passport = database, venue, risk, passport
        self.market = market
        self.leader = leader
        """Which process may act. None only where one process is all there is, as in tests."""
        self.verifier = verifier
        self.clock = clock or (lambda: datetime.now(UTC))
        self.intent_ttl = intent_ttl
        self.reported: dict[str, models.Order] = {}
        """What the venue last reported of an order and is not stored yet, by order ID."""

    @property
    def db(self) -> Database:
        if self.database is None:
            raise ApiError.dependency_unavailable("The database")
        return self.database

    async def ready(self) -> bool:
        if None in (self.database, self.venue, self.risk, self.passport):
            return False
        return await self.db.ping()

    def require_lead(self) -> None:
        """Refuse, with nothing stored, when another process looks after the orders or this
        one is still making sure of what it took over."""
        if self.leader is not None:
            self.leader.require()

    # Access ----------------------------------------------------------------------------

    @staticmethod
    def may_trade(principal: Principal, account_id: str) -> None:
        if principal.actor_type != "USER" or not principal.has_any_role(TRADERS):
            raise ApiError.forbidden("Your role cannot place orders.")
        if not principal.can_access_account(account_id):
            raise ApiError.forbidden("You do not have access to this account.")
        safety.assert_simulated_mode(models.ExecutionMode.PAPER)

    @staticmethod
    def may_read(principal: Principal, account_id: str) -> bool:
        return principal.has_any_role(OVERSEERS) or principal.can_access_account(account_id)

    # Reading ---------------------------------------------------------------------------

    async def _row(self, conn: Connection, order_id: str, *, lock: bool = False) -> Row | None:
        if lock:
            cursor = await conn.execute("SELECT * FROM orders WHERE order_id = %s FOR UPDATE", [order_id])  # fmt: skip
        else:
            cursor = await conn.execute("SELECT * FROM orders WHERE order_id = %s", [order_id])
        return await cursor.fetchone()

    async def _fills(self, conn: Connection, order_id: str) -> list[Row]:
        cursor = await conn.execute(
            "SELECT * FROM fills WHERE order_id = %s ORDER BY executed_at, venue_execution_id",
            [order_id],
        )
        return list(await cursor.fetchall())

    async def view(self, conn: Connection, row: Row) -> models.Order:
        return order_model(row, await self._fills(conn, row["order_id"]))

    async def get(self, tenant_id: str, order_id: str) -> models.Order | None:
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id)
            return await self.view(conn, row) if row else None

    # State changes ---------------------------------------------------------------------

    async def _move(
        self, conn: Connection, row: Row, state: str, *, reasons: list[str] | None = None, **columns: Any
    ) -> Row:  # fmt: skip
        """Change the state of a locked order, publish it, and queue its record."""
        now = self.clock()
        columns |= {"state": state, "state_sequence": row["state_sequence"] + 1, "updated_at": now}
        if reasons is not None:
            columns["reason_codes"] = Jsonb(reasons)
        names = list(columns)
        assert all(name.isidentifier() for name in names)
        assignments = ", ".join(f"{name} = %s" for name in names)
        updated = await (
            await conn.execute(
                f"UPDATE orders SET {assignments} WHERE order_id = %s RETURNING *",  # noqa: S608
                [*(columns[name] for name in names), row["order_id"]],
            )
        ).fetchone()
        assert updated is not None
        await self._publish(conn, updated, "order.state/v1", await self.view(conn, updated), updated["state_sequence"])  # fmt: skip
        if updated["reservation_id"]:  # only an approved decision carries order events
            await self._follow_up(conn, updated, "PASSPORT", "ORDER_STATE", {"order_id": updated["order_id"], "state": state})  # fmt: skip
        return updated

    async def _publish(self, conn: Connection, row: Row, topic: str, payload: Any, sequence: int) -> None:  # fmt: skip
        envelope = new_event(
            topic, payload, producer="oms", correlation_id=row["decision_id"], sequence=sequence,
            tenant_id=row["tenant_id"], event_time=self.clock(),
        )  # fmt: skip
        await conn.execute(
            "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s)",
            [envelope.event_id, row["tenant_id"], envelope.event_type, Jsonb(envelope.to_wire())],
        )

    async def _follow_up(self, conn: Connection, row: Row, kind: str, action: str, payload: dict[str, Any]) -> None:  # fmt: skip
        await conn.execute(
            "INSERT INTO follow_ups (tenant_id, order_id, kind, action, payload) VALUES (%s, %s, %s, %s, %s)",
            [row["tenant_id"], row["order_id"], kind, action, Jsonb(payload)],
        )

    async def _end_unsent(self, tenant_id: str, order_id: str, state: str, reasons: list[str], *, release: bool) -> Row:  # fmt: skip
        """End an order that never reached the venue, giving back whatever risk holds for it."""
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            if row["state"] in FINAL:
                return row
            if release and row["reservation_id"]:
                await self._follow_up(conn, row, "RISK", "release", {"reason": "REJECTED", "evidence_ref": order_id})  # fmt: skip
            return await self._move(conn, row, state, reasons=reasons)

    # Submit ----------------------------------------------------------------------------

    def _intent(self, tenant_id: str, request: models.OrderRequest, *, source: str, replaces: str | None, origin: Origin | None = None) -> models.OrderIntent:  # fmt: skip
        now = self.clock()
        draft = models.OrderIntent.model_validate(
            {
                "intent_id": new_id("intent"),
                "tenant_id": tenant_id,
                "account_id": request.account_id,
                "instrument_id": request.instrument_id,
                "side": request.side.value,
                "type": request.type.value,
                "quantity": request.quantity,
                "limit_price": request.limit_price,
                "stop_price": request.stop_price,
                "time_in_force": request.time_in_force.value,
                "client_order_id": request.client_order_id,
                "source": origin.source if origin else source,
                "bot_id": origin.bot_id if origin else None,
                "strategy_version_id": origin.strategy_version_id if origin else None,
                "mandate_id": origin.mandate_id if origin else None,
                "mode": "PAPER",
                "decision_id": request.decision_id or new_id("decision"),
                "replaces_order_id": replaces,
                "decision_time": now,
                "expires_at": now + self.intent_ttl,
                "intent_hash": "0" * 64,
            }
        )
        return draft.model_copy(update={"intent_hash": canonical.hash_excluding(draft, "intent_hash")})  # fmt: skip

    async def create(
        self, tenant_id: str, request: models.OrderRequest, *, replaces: str | None = None,
        origin: Origin | None = None, price_sources: list[dict[str, Any]] | None = None,
    ) -> tuple[Row, bool]:  # fmt: skip
        """Store the order as CREATED. Returns it and whether it is new: the same client
        order ID with the same terms is the same order, with other terms it is refused.
        ``price_sources`` are the sources that may not be shared, when the caller already
        has them from the market data service; otherwise they are asked for here."""
        _check_terms(request)
        self.require_lead()
        if price_sources is None:
            price_sources = await self.price_sources(tenant_id, request.instrument_id)
        terms: dict[str, Any] = request.to_wire()
        if origin is not None:
            terms["origin"] = [origin.source, origin.bot_id, origin.strategy_version_id, origin.mandate_id]  # fmt: skip
        request_hash = canonical.sha256_hex(terms)
        source = "AI_ASSISTED" if request.decision_id else "MANUAL"
        intent = self._intent(tenant_id, request, source=source, replaces=replaces, origin=origin)
        now = self.clock()
        async with self.db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    """
                    INSERT INTO orders (tenant_id, order_id, account_id, client_order_id, request_hash,
                                        state, intent, intent_hash, decision_id, quantity, venue,
                                        replaces_order_id, created_at, updated_at, price_sources)
                    VALUES (%s, %s, %s, %s, %s, 'CREATED', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, account_id, client_order_id) DO NOTHING
                    RETURNING *
                    """,
                    [
                        tenant_id,
                        new_id("order"),
                        request.account_id,
                        request.client_order_id,
                        request_hash,
                        Jsonb(intent.to_wire()),
                        intent.intent_hash,
                        intent.decision_id,
                        request.quantity,
                        VENUE,
                        replaces,
                        now,
                        now,
                        Jsonb(price_sources),
                    ],
                )
            ).fetchone()
            if row is not None:
                await self._publish(conn, row, "order.state/v1", order_model(row, []), 0)
                return row, True
            existing = await (
                await conn.execute(
                    "SELECT * FROM orders WHERE account_id = %s AND client_order_id = %s",
                    [request.account_id, request.client_order_id],
                )
            ).fetchone()
            assert existing is not None
            if existing["request_hash"] != request_hash:
                raise ApiError.conflict("This client order ID was already used for a different order.")  # fmt: skip
            return existing, False

    async def price_sources(self, tenant_id: str, instrument_id: str) -> list[dict[str, Any]]:
        """The instrument's price sources that may not be shared, as the market data service
        states them. When the service cannot say, the answer is "unknown, not for sharing":
        the order still gets its record, risk still decides it, and no copy of that record
        is taken to be free to share."""
        instrument = await self.known_instrument(tenant_id, instrument_id)
        return await self.sources_of(tenant_id, instrument_id, instrument)

    async def known_instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:  # fmt: skip
        """The instrument as the market data service states it. None when it is not known
        or the service cannot say."""
        if self.market is None:
            return None
        try:
            return await self.market.instrument(tenant_id, instrument_id)
        except Unavailable:
            return None

    async def sources_of(
        self, tenant_id: str, instrument_id: str, instrument: models.Instrument | None
    ) -> list[dict[str, Any]]:
        """``price_sources`` for an instrument that was read already."""
        if self.market is None or instrument is None:
            return [dict(pricing.UNKNOWN)]
        try:
            quote = await self.market.quote(tenant_id, instrument_id)
        except Unavailable:
            return [dict(pricing.UNKNOWN)]
        return pricing.restricted_sources(instrument, quote)

    async def process(self, tenant_id: str, order_id: str, *, manual: bool, candidate_strategy: str = MANUAL_STRATEGY) -> Row:  # fmt: skip
        """Take a CREATED order through risk, the record and the venue. With ``manual`` the
        order manager starts the record itself; ``candidate_strategy`` names what the
        candidate stands for, and the Passport decides whether this service may record it."""
        if self.risk is None or self.passport is None or self.venue is None:
            return await self._end_unsent(tenant_id, order_id, "REJECTED", ["INCOMPLETE_EVIDENCE"], release=False)  # fmt: skip
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id)
        assert row is not None
        if row["state"] != "CREATED":
            return row
        intent = models.OrderIntent.model_validate(row["intent"])

        if manual:  # an order placed by hand starts its own record
            try:
                # Whose price the order is made on goes into the record.
                sources = list(row["price_sources"])
                await self.passport.append(
                    tenant_id, decision_id=row["decision_id"], event_type="CANDIDATE_ADMITTED",
                    event_time=intent.decision_time,
                    payload=_manual_candidate(intent, candidate_strategy, sources),
                    key=f"oms-{order_id}-candidate",
                )  # fmt: skip
            except (Unavailable, Refused) as exc:
                log.warning("order %s: no record could be started: %s", order_id, exc)
                return await self._end_unsent(tenant_id, order_id, "REJECTED", ["INCOMPLETE_EVIDENCE"], release=False)  # fmt: skip

        await tell_risk_first(self, intent)
        try:
            decision = await self.risk.reserve(intent, f"oms-{order_id}-reserve")
        except (Unavailable, Refused) as exc:  # risk cannot answer: the answer is no
            log.warning("order %s: no risk decision: %s", order_id, exc)
            return await self._end_unsent(tenant_id, order_id, "RISK_REJECTED", ["INCOMPLETE_EVIDENCE"], release=False)  # fmt: skip
        reservation = decision.reservation
        sound = (
            decision.intent_hash == intent.intent_hash
            and decision.intent_id == intent.intent_id
            and decision.simulated is True
        )
        if decision.outcome.value != "APPROVED" or not sound:
            reasons = [c.value for c in decision.reason_codes] if sound else ["INCOMPLETE_EVIDENCE"]
            async with self.db.tenant(tenant_id) as conn:
                row = await self._row(conn, order_id, lock=True)
                assert row is not None
                return await self._move(conn, row, "RISK_REJECTED", reasons=reasons, risk_decision_id=decision.risk_decision_id)  # fmt: skip
        if reservation is None or not decision.passport_event_hash:
            # An approval with nothing held or nothing signed is not one we act on.
            async with self.db.tenant(tenant_id) as conn:
                row = await self._row(conn, order_id, lock=True)
                assert row is not None
                if reservation is not None:
                    row = {**row, "reservation_id": reservation.reservation_id}
                    await self._follow_up(conn, row, "RISK", "release", {"reason": "REJECTED", "evidence_ref": order_id})  # fmt: skip
                return await self._move(conn, row, "REJECTED", reasons=["INCOMPLETE_EVIDENCE"], risk_decision_id=decision.risk_decision_id)  # fmt: skip

        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            row = await self._move(
                conn, row, "APPROVED", reasons=["OK"],
                risk_decision_id=decision.risk_decision_id, reservation_id=reservation.reservation_id,
            )  # fmt: skip
        return await self._send(tenant_id, order_id)

    async def _send(self, tenant_id: str, order_id: str) -> Row:
        """Recheck with risk, mark SUBMITTING, then hand the order to the venue."""
        assert self.risk is not None and self.venue is not None
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id)
        assert row is not None and row["state"] == "APPROVED"
        try:
            await self.risk.reservation(
                tenant_id, row["reservation_id"], "confirm", {"intent_hash": row["intent_hash"]},
                f"oms-{order_id}-confirm",
            )  # fmt: skip
        except Refused as exc:
            reasons = exc.reason_codes or (["HALTED"] if exc.status == 423 else ["EXPIRED"])
            return await self._end_unsent(tenant_id, order_id, "REJECTED", reasons, release=True)
        except Unavailable:
            return await self._end_unsent(tenant_id, order_id, "REJECTED", ["INCOMPLETE_EVIDENCE"], release=True)  # fmt: skip

        epoch = self.leader.epoch if self.leader else None
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            if row["state"] != "APPROVED":
                return row
            row = await self._move(conn, row, "SUBMITTING")
            order = await self.view(conn, row)
        if self.leader is not None and not self.leader.may_send(epoch):
            # Another process may act by now, and would settle this order as never sent.
            log.warning("order %s: not sent, the lead is no longer certain", order_id)
            return await self.mark_unknown(tenant_id, order_id)
        try:
            seen = await self.venue.submit(order)
        except Exception as exc:  # the outcome is not known; never send again
            log.warning("order %s: submission outcome unknown: %s", order_id, type(exc).__name__)
            return await self.mark_unknown(tenant_id, order_id)
        return await self.apply(tenant_id, order_id, seen)

    async def mark_unknown(self, tenant_id: str, order_id: str) -> Row:
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            if row["state"] != "SUBMITTING":
                return row
            await self._follow_up(conn, row, "RISK", "unknown", {"evidence_ref": f"{order_id}:submit-timeout"})  # fmt: skip
            return await self._move(conn, row, "UNKNOWN", reasons=["UNKNOWN_ORDER"])

    # What the venue reports --------------------------------------------------------------

    async def apply(self, tenant_id: str, order_id: str, seen: models.Order) -> Row:
        """Bring an order in line with what the venue reports. Safe to repeat: a fill already
        recorded is skipped, and a state already reached is not reached again."""
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            if seen.account_id != row["account_id"] or seen.intent.client_order_id != row["client_order_id"]:  # fmt: skip
                raise ValueError("the venue report is for another order")
            if row["state"] in FINAL:
                return row
            quantity = Decimal(row["quantity"])
            count = len(await self._fills(conn, order_id))
            for fill in sorted(seen.fills or [], key=lambda f: (f.executed_at, f.venue_execution_id)):  # fmt: skip
                filled = Decimal(row["filled_quantity"])
                if not fill.simulated or fill.quantity <= 0:
                    raise ValueError("the venue reported a fill the order cannot have")
                marks = {"fill_id": new_id("fill"), "order_id": order_id, "sharing_notice": _notice(row)}  # fmt: skip
                stored = fill.model_copy(update=marks)
                inserted = await (
                    await conn.execute(
                        """
                        INSERT INTO fills (tenant_id, fill_id, order_id, account_id, venue,
                                           venue_execution_id, quantity, price, fill, executed_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, venue, account_id, venue_execution_id) DO NOTHING
                        RETURNING fill_id
                        """,
                        [
                            tenant_id,
                            stored.fill_id,
                            order_id,
                            row["account_id"],
                            stored.venue,
                            stored.venue_execution_id,
                            stored.quantity,
                            stored.price.amount,
                            Jsonb(stored.to_wire()),
                            stored.executed_at,
                        ],
                    )
                ).fetchone()
                if inserted is None:
                    continue  # delivered before
                count += 1
                total = filled + stored.quantity
                if total > quantity:  # rolls the whole report back
                    raise ValueError("the venue reported more fills than the order's quantity")
                row = await (
                    await conn.execute(
                        """
                        UPDATE orders SET filled_quantity = %s, filled_value = filled_value + %s,
                                          currency = %s WHERE order_id = %s RETURNING *
                        """,
                        [
                            total,
                            stored.quantity * stored.price.amount,
                            stored.price.currency,
                            order_id,
                        ],
                    )
                ).fetchone()
                assert row is not None
                await self._publish(conn, row, "trade.fill/v1", stored, count)
                await self._follow_up(
                    conn, row, "RISK", "release",
                    {
                        "reason": "FILLED" if total == quantity else "PARTIALLY_FILLED",
                        "fill_quantity": str(stored.quantity), "fill_price": str(stored.price.amount),
                        "venue_execution_id": stored.venue_execution_id, "evidence_ref": stored.fill_id,
                    },
                )  # fmt: skip
                await self._follow_up(conn, row, "PASSPORT", "FILL", {"fill_id": stored.fill_id, "order_id": order_id})  # fmt: skip

            filled = Decimal(row["filled_quantity"])
            target = seen.state.value
            if filled == quantity:
                target = "FILLED"
            elif target == "FILLED":
                raise ValueError("the venue says filled but the fills do not add up")
            elif target in ("ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED"):
                target = "PARTIALLY_FILLED" if filled > 0 else target
                if row["state"] in ("CANCEL_PENDING", "REPLACE_PENDING"):
                    target = row["state"]  # still waiting for the venue to act on the request
            if row["state"] == "UNKNOWN" and target not in FINAL:
                # Found at the venue: the reservation goes back to a confirmed one.
                await self._follow_up(conn, row, "RISK", "confirm", {"intent_hash": row["intent_hash"], "evidence_ref": f"{order_id}:found-at-venue"})  # fmt: skip
            if target in ("CANCELED", "REJECTED", "EXPIRED"):
                await self._follow_up(conn, row, "RISK", "release", {"reason": target, "evidence_ref": f"{order_id}:{target.lower()}"})  # fmt: skip
            changes: dict[str, Any] = {}
            if seen.venue_order_id and not row["venue_order_id"]:
                changes["venue_order_id"] = seen.venue_order_id
            if target != row["state"]:
                reasons = ["OK"] if target not in ("REJECTED", "EXPIRED") else [target if target == "EXPIRED" else "NO_TRADE"]  # fmt: skip
                row = await self._move(conn, row, target, reasons=reasons, **changes)
            elif changes:
                await conn.execute("UPDATE orders SET venue_order_id = %s WHERE order_id = %s", [changes["venue_order_id"], order_id])  # fmt: skip
                row = {**row, **changes}
            return row

    async def resolve_unknown(self, tenant_id: str, order_id: str) -> Row:
        """Ask the venue about an UNKNOWN order. Found: carry on from what it reports.
        Not known to the venue: it was never accepted, so it ends and its reservation is
        given back. It is not sent again."""
        assert self.venue is not None
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id)
        assert row is not None
        if row["state"] != "UNKNOWN":
            return row
        seen = await self.venue.query(row["account_id"], row["client_order_id"])
        if seen is not None:
            row = await self.apply(tenant_id, order_id, seen)
            if row["cancel_requested"] and row["state"] not in FINAL:
                row = await self.cancel(tenant_id, order_id)
            return row
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            assert row is not None
            if row["state"] != "UNKNOWN":
                return row
            await self._follow_up(conn, row, "RISK", "release", {"reason": "REJECTED", "evidence_ref": f"{order_id}:not-at-venue"})  # fmt: skip
            return await self._move(conn, row, "REJECTED", reasons=["UNKNOWN_ORDER"])

    # Cancel and replace ------------------------------------------------------------------

    async def cancel(self, tenant_id: str, order_id: str) -> Row:
        """Ask for a cancel. The order is CANCELED only when the venue says so; a fill that
        got there first stands."""
        assert self.venue is not None
        if self.leader is not None and self.leader.epoch is None:
            self.leader.require()
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            if row is None:
                raise ApiError.not_found("Order")
            if row["state"] in FINAL:
                return row
            if row["state"] not in AT_VENUE:
                # Not yet at the venue, or UNKNOWN: remember the wish and act when it is known.
                await conn.execute("UPDATE orders SET cancel_requested = true WHERE order_id = %s", [order_id])  # fmt: skip
                return {**row, "cancel_requested": True}
            if row["state"] != "CANCEL_PENDING":
                row = await self._move(conn, row, "CANCEL_PENDING", cancel_requested=True)
            order = await self.view(conn, row)
        try:
            seen = await self.venue.cancel(order)
        except Exception as exc:  # stays CANCEL_PENDING; the worker asks again
            log.warning("order %s: cancel not confirmed: %s", order_id, type(exc).__name__)
            return row
        return await self.apply(tenant_id, order_id, seen)

    async def replace(self, principal: Principal, order_id: str, change: models.OrderReplace) -> Row:  # fmt: skip
        """New terms are a new order: it is risk-checked in full and recorded on its own,
        and the old order is cancelled first. If the old order changed in between (a fill,
        a cancel), nothing is sent and the caller is told to look again."""
        tenant_id = principal.tenant_id
        if change.quantity is None and change.limit_price is None and change.stop_price is None:
            raise ApiError.validation("A replace needs a new quantity or price.")
        self.require_lead()
        async with self.db.tenant(tenant_id) as conn:
            old = await self._row(conn, order_id, lock=True)
            if old is None or not self.may_read(principal, old["account_id"]):
                raise ApiError.not_found("Order")
            self.may_trade(principal, old["account_id"])
            if old["state"] not in ("ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED"):
                raise ApiError.conflict(f"An order that is {old['state']} cannot be replaced.")
            old = await self._move(conn, old, "REPLACE_PENDING")
            tried = await (
                await conn.execute(
                    "SELECT count(*) AS n FROM orders WHERE replaces_order_id = %s AND state = ANY(%s)",
                    [order_id, list(FINAL)],
                )
            ).fetchone()
            assert tried is not None
        intent = old["intent"]
        filled_before = Decimal(old["filled_quantity"])
        total = change.quantity if change.quantity is not None else Decimal(old["quantity"])
        if total <= filled_before:
            await self._restore(tenant_id, order_id)
            raise ApiError.conflict("The new quantity is not more than what already filled.")
        # The same change asked for twice is one order, but not when the earlier one ended
        # without being sent: that attempt is over, and asking again is a new one. The order
        # replaced is part of the name, so going back to an earlier price is a new order too.
        wanted = {**change.to_wire(), "attempt": tried["n"], "replaces": order_id}
        suffix = hashlib.sha256(canonical.canonical_bytes(wanted)).hexdigest()[:8]
        request = models.OrderRequest.model_validate(
            {
                "account_id": old["account_id"],
                "instrument_id": intent["instrument_id"],
                "side": intent["side"],
                "type": intent["type"],
                "quantity": total - filled_before,
                "limit_price": change.limit_price
                if change.limit_price is not None
                else intent.get("limit_price"),
                "stop_price": change.stop_price
                if change.stop_price is not None
                else intent.get("stop_price"),
                "time_in_force": intent["time_in_force"],
                "client_order_id": f"{old['client_order_id'][:52]}-r{suffix}",
            }
        )
        # Would risk take the new terms? Asked before the old order is touched, so a refusal
        # leaves it working as it was.
        try:
            if self.risk is None:
                raise Unavailable("risk is not configured")
            asked = self._intent(tenant_id, request, source="MANUAL", replaces=order_id)
            await tell_risk_first(self, asked)
            preview = await self.risk.preview(asked)
        except (Unavailable, Refused) as exc:
            await self._restore(tenant_id, order_id)
            raise ApiError.dependency_unavailable("The risk service") from exc
        if not preview.would_be_accepted:
            await self._restore(tenant_id, order_id)
            raise ApiError.risk_rejected(
                [c.value for c in preview.reason_codes],
                "The new terms would be refused. The order is unchanged.",
            )
        try:
            new, created = await self.create(tenant_id, request, replaces=order_id)
        except ApiError:
            await self._restore(tenant_id, order_id)
            raise
        if not created:
            await self._restore(tenant_id, order_id)
            return new
        # Cancel the old order before the new one can be sent, so both never work together.
        # An order that somebody else cancelled meanwhile was not wanted any more, in any terms.
        old, ours = await self.cancel_for_replace(tenant_id, order_id)
        if not ours or old["state"] != "CANCELED" or Decimal(old["filled_quantity"]) != filled_before:  # fmt: skip
            await self._end_unsent(tenant_id, new["order_id"], "REJECTED", ["NO_TRADE"], release=False)  # fmt: skip
            await self._restore(tenant_id, order_id)
            raise ApiError.conflict("The order changed while it was being replaced. Check it and try again.")  # fmt: skip
        async with self.db.tenant(tenant_id) as conn:
            await conn.execute("UPDATE orders SET replaced_by_order_id = %s WHERE order_id = %s", [new["order_id"], order_id])  # fmt: skip
        return await self.process(tenant_id, new["order_id"], manual=True)

    async def cancel_for_replace(self, tenant_id: str, order_id: str) -> tuple[Row, bool]:
        """Cancel the old order. Also says whether this replace is what ended it: false when a
        cancel was asked for on its own account or the order had ended before."""
        assert self.venue is not None
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id)
            assert row is not None
            if row["state"] != "REPLACE_PENDING":
                return row, False
            order = await self.view(conn, row)
        try:
            seen = await self.venue.cancel(order)
        except Exception:
            return row, False
        row = await self.apply(tenant_id, order_id, seen)
        return row, not row["cancel_requested"]

    async def _restore(self, tenant_id: str, order_id: str) -> None:
        """Take an order out of REPLACE_PENDING when the replace did not go ahead."""
        async with self.db.tenant(tenant_id) as conn:
            row = await self._row(conn, order_id, lock=True)
            if row is not None and row["state"] == "REPLACE_PENDING":
                back = "PARTIALLY_FILLED" if Decimal(row["filled_quantity"]) > 0 else "WORKING"
                await self._move(conn, row, back)


def _check_terms(request: models.OrderRequest) -> None:
    kind = request.type.value
    if request.quantity <= 0:
        raise ApiError.validation("Quantity must be more than zero.")
    if kind in ("LIMIT", "STOP_LIMIT") and (request.limit_price is None or request.limit_price <= 0):  # fmt: skip
        raise ApiError.validation("This order type needs a limit price.")
    if kind in ("STOP", "STOP_LIMIT") and (request.stop_price is None or request.stop_price <= 0):
        raise ApiError.validation("This order type needs a stop price.")
    if kind == "MARKET" and (request.limit_price is not None or request.stop_price is not None):
        raise ApiError.validation("A market order has no limit or stop price.")


def _manual_candidate(
    intent: models.OrderIntent,
    strategy_version: str = MANUAL_STRATEGY,
    sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The record's first event for an order a person placed by hand: what was asked, and
    nothing a strategy or model would claim. ``sources`` are the price sources that may not
    be shared; with none the candidate has no such field."""
    body: dict[str, Any] = {
        "candidate_id": new_id("candidate"),
        "decision_id": intent.decision_id,
        "tenant_id": intent.tenant_id,
        "account_scope": intent.account_id,
        "strategy_version": strategy_version,
        "instrument_ids": [intent.instrument_id],
        "venue_ids": [VENUE],
        "side": intent.side.value,
        "observation_time": intent.decision_time,
        "expiry_time": intent.expires_at,
        "quantity": intent.quantity,
        "policy_version": "manual-order",
        "eligibility_status": "UNKNOWN",
        "decision_code": "RECEIVED",
        "decision_reason": "MANUAL_OVERRIDE",
        "candidate_hash": "0" * 64,
        "trace_id": intent.intent_id,
        "mode": "PAPER",
        "simulated": True,
    }
    body = pricing.mark(body, sources or [])
    return pricing.seal(models.OpportunityCandidate.model_validate(body))
