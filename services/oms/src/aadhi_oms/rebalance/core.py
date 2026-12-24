"""Building a rebalancing proposal.

The proposal is bounded by an approved mandate (its account, strategy version, instruments
and capital) and by the risk service, which is shown every proposed order. It places nothing
and reserves nothing; a person who agrees submits the orders, and each is then decided by
risk again like any other order.
"""

from __future__ import annotations

import secrets
from decimal import Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_sdk import canonical
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError

from aadhi_oms import pricing
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.ports import MarketPort, Refused, Unavailable
from aadhi_oms.rebalance import plan as planning
from aadhi_oms.rebalance.ports import Books, InstrumentTerms, Mandates

__all__ = ["Rebalancer"]


class Rebalancer:
    def __init__(
        self,
        oms: Oms,
        *,
        mandates: Mandates | None,
        books: Books | None,
        terms: InstrumentTerms | None,
        market: MarketPort | None,
    ) -> None:
        self.oms, self.mandates, self.books = oms, mandates, books
        self.terms, self.market = terms, market

    async def _mandate(self, tenant: str, body: models.RebalanceRequest) -> models.Mandate:
        assert self.mandates is not None
        try:
            mandate = await self.mandates.mandate(tenant, body.account_id, body.mandate_id)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The risk service") from exc
        if mandate is None or mandate.account_id != body.account_id:
            raise ApiError.not_found("Mandate")
        now = self.oms.clock()
        if mandate.status.value != "APPROVED" or mandate.terms.expires_at <= now:
            raise ApiError.conflict("A proposal needs an approved mandate that has not expired.")
        if body.strategy_version_id not in mandate.terms.strategy_version_ids:
            raise ApiError.conflict("The mandate does not name this strategy version.")
        if mandate.terms.mode.value != "PAPER":
            raise ApiError.conflict("The mandate is not for paper trading.")
        return mandate

    async def _terms(
        self, tenant: str, instrument_id: str, currency: str, sources: list[dict[str, Any]]
    ) -> planning.Terms | None:
        """Terms with a fresh price in the capital's currency, or None. The price sources
        that may not be shared are added to ``sources``."""
        assert self.terms is not None and self.market is not None
        try:
            instrument = await self.terms.instrument(tenant, instrument_id)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The market data service") from exc
        quote = await self.market.quote(tenant, instrument_id)
        if instrument is not None:
            sources.extend(pricing.restricted_sources(instrument, quote))
        if instrument is None or instrument.status.value != "ACTIVE" or instrument.quote_currency != currency:  # fmt: skip
            return None
        if quote is None or quote.stale:
            return None
        if quote.bid is not None and quote.ask is not None:
            price = (quote.bid + quote.ask) / 2
        elif quote.last is not None:
            price = quote.last
        else:
            return None
        return planning.Terms(
            price=price,
            multiplier=instrument.contract_multiplier
            if instrument.contract_multiplier is not None
            else Decimal(1),
            lot_size=instrument.lot_size,
            min_quantity=instrument.min_quantity
            if instrument.min_quantity is not None
            else instrument.lot_size,
        )

    async def propose(self, principal: Principal, body: models.RebalanceRequest, *, authorization: str) -> models.RebalanceProposal:  # fmt: skip
        self.oms.may_trade(principal, body.account_id)
        if None in (self.mandates, self.books, self.terms, self.market) or self.oms.risk is None:
            raise ApiError.dependency_unavailable("A service the proposal needs")
        assert self.books is not None
        tenant = principal.tenant_id
        mandate = await self._mandate(tenant, body)
        ceiling = mandate.terms.max_capital
        capital = body.capital or ceiling
        if capital.currency != ceiling.currency:
            raise ApiError.validation(f"The capital of this mandate is in {ceiling.currency}.")
        if capital.amount <= 0 or capital.amount > ceiling.amount:
            raise ApiError.validation("The capital must be above zero and at most the capital of the mandate.")  # fmt: skip
        targets = [(t.instrument_id, t.weight_pct) for t in body.targets]
        try:
            holdings = await self.books.holdings(body.account_id, authorization=authorization)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The ledger") from exc
        allowed = frozenset(mandate.terms.instrument_ids)
        sources: list[dict[str, Any]] = []
        known = {
            instrument_id: await self._terms(tenant, instrument_id, capital.currency, sources)
            for instrument_id, _ in targets
            if instrument_id in allowed
        }
        try:
            lines = planning.plan(capital.amount, targets, holdings, known, allowed)
        except ValueError as error:
            raise ApiError.validation(f"{str(error)[:1].upper()}{str(error)[1:]}.") from None

        def money(amount: Decimal | None) -> dict[str, Any] | None:
            return None if amount is None else {"amount": amount, "currency": capital.currency}

        shown: list[dict[str, Any]] = []
        for line in lines:
            action, quantity, note = line.action, line.quantity, line.note
            reasons: list[str] = []
            order: dict[str, Any] | None = None
            notional = line.notional
            if action == "BLOCKED":
                reasons = ["STALE_DATA" if line.instrument_id in allowed else "INELIGIBLE"]
            elif action in ("BUY", "SELL"):
                request = models.OrderRequest.model_validate(
                    {
                        "account_id": body.account_id, "instrument_id": line.instrument_id,
                        "side": action, "type": "MARKET", "quantity": quantity,
                        "time_in_force": "DAY",
                        "client_order_id": f"rebalance-{secrets.token_hex(12)}",
                    }
                )  # fmt: skip
                seen = await self._ask_risk(tenant, request, body)
                if seen.would_be_accepted:
                    order = request.to_wire()
                    if seen.estimated_notional is not None:
                        notional = seen.estimated_notional.amount
                else:
                    # Not made smaller to fit: a refusal is shown as it is.
                    action, quantity, notional = "BLOCKED", Decimal(0), None
                    reasons = [code.value for code in seen.reason_codes]
                    failed = [check.check for check in seen.checks if not check.passed]
                    note = "The risk service would refuse this order" + (f" ({', '.join(failed)})." if failed else ".")  # fmt: skip
            shown.append(
                {
                    "instrument_id": line.instrument_id,
                    "target_weight_pct": line.weight_pct,
                    "target_value": money(line.target_value),
                    "current_quantity": line.held,
                    "current_value": money(line.current_value),
                    "action": action,
                    "quantity": quantity,
                    "estimated_notional": money(notional),
                    "reason_codes": reasons,
                    "note": note,
                    "order": order,
                }
            )
        return models.RebalanceProposal.model_validate(
            {
                "account_id": body.account_id,
                "mandate_id": body.mandate_id,
                "capital": capital,
                "unallocated_pct": planning.unallocated([w for _, w in targets]),
                "lines": shown,
                "as_of": self.oms.clock(),
                "mode": "PAPER",
                "simulated": True,
                "sharing_notice": pricing.notice(pricing.merged(sources)),
            }
        )

    async def _ask_risk(self, tenant: str, request: models.OrderRequest, body: models.RebalanceRequest) -> models.RiskPreview:  # fmt: skip
        """What risk would decide for the order as an order under the mandate."""
        assert self.oms.risk is not None
        wire: dict[str, Any] = self.oms._intent(tenant, request, source="MANUAL", replaces=None).to_wire()  # fmt: skip
        wire |= {
            "source": "REBALANCE",
            "mandate_id": body.mandate_id,
            "strategy_version_id": body.strategy_version_id,
        }
        draft = models.OrderIntent.model_validate(wire)
        intent = draft.model_copy(update={"intent_hash": canonical.hash_excluding(draft, "intent_hash")})  # fmt: skip
        try:
            return await self.oms.risk.preview(intent)
        except (Unavailable, Refused) as exc:
            raise ApiError.dependency_unavailable("The risk service") from exc
