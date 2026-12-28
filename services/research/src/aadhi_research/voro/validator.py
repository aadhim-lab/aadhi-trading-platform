"""The independent validator: re-checks a candidate before it may be proposed.

It shares no code with the engine or the cost model. It reads the candidate as recorded,
redoes the arithmetic its own way and checks the verdict against the policy. Its result is
an attestation bound to the candidate hash. An attestation says the record is sound; it
does not authorise risk and it is not an approval.
"""

from __future__ import annotations

import decimal
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import currency_exponent

from aadhi_research.voro.policy import VoroPolicy

__all__ = ["CHECKLIST_VERSION", "VALIDATOR_IDENTITY", "attest"]

VALIDATOR_IDENTITY: Final = "voro-validator@1"
CHECKLIST_VERSION: Final = "voro-checks@4"
"""@2 counts the depository charge, where a venue's schedule has one, in the total. @3 counts
the allowance for an order sent again the same way, re-derives the opportunity score, checks
the order size against the venue's and, where the policy asks for it, the holding behind a
sale. @4 asks for the account's settlement currency where the policy does, and for a priced
conversion when it is another one. A record without those is checked exactly as before."""
ATTESTATION_TTL: Final = timedelta(seconds=60)
_UNHASHED: Final = frozenset(
    {"candidate_hash", "validator_result", "decision_code", "decision_reason", "reason_codes"}
)
_COST_PARTS: Final = (
    "brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees",
    "spread", "slippage", "funding", "fx",
)  # fmt: skip
_OPTIONAL_COST_PARTS: Final = ("depository", "execution_failure")
"""Charged on some venues only. Counted when the record has them."""
_SIMULATED_MODES: Final = frozenset({"RESEARCH", "PAPER"})


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _round(amount: Decimal, currency: str, mode: str) -> Decimal:
    return amount.quantize(Decimal(1).scaleb(-currency_exponent(currency)), rounding=mode)


def _findings(candidate: Mapping[str, Any], policy: VoroPolicy, now: datetime) -> list[str]:
    """Reason codes for everything wrong with the record. Empty when it is sound."""
    found: list[str] = []

    def fail(code: str = "INCOMPLETE_EVIDENCE") -> None:
        if code not in found:
            found.append(code)

    recomputed = sha256_hex({k: v for k, v in candidate.items() if k not in _UNHASHED})
    if candidate.get("candidate_hash") != recomputed:
        fail()
    if candidate.get("simulated") is not True or candidate.get("mode") not in _SIMULATED_MODES:
        fail("LIVE_TRADING_DISABLED")
    if candidate.get("policy_version") != policy.version:
        fail()

    currency = candidate.get("currency")
    quantity = Decimal(candidate["quantity"]) if candidate.get("quantity") else None
    multiplier = Decimal(candidate.get("contract_multiplier") or "1")
    units = quantity * multiplier if quantity is not None else None
    quote = candidate.get("quote") or {}
    bid = Decimal(quote["bid"]) if quote.get("bid") else None
    ask = Decimal(quote["ask"]) if quote.get("ask") else None
    reference = Decimal(candidate["reference_price"]) if candidate.get("reference_price") else None
    if reference is not None and (bid is None or ask is None or reference != (bid + ask) / 2):
        fail()

    cost = candidate.get("cost_breakdown")
    total: Decimal | None = None
    if cost is not None:
        parts = [Decimal(cost[name]) for name in _COST_PARTS if cost.get(name) is not None]
        extra = [Decimal(cost[name]) for name in _OPTIONAL_COST_PARTS if cost.get(name) is not None]
        total = Decimal(cost["total"])
        if (
            len(parts) != len(_COST_PARTS)
            or any(p < 0 for p in [*parts, *extra])
            or sum(parts) + sum(extra) != total
        ):
            fail()
        if cost.get("currency") != currency:
            fail()
        # Whatever the fee schedule says, a round trip cannot cost less than the spread.
        if units is None or bid is None or ask is None or total < (ask - bid) * units:
            fail(
                "COST_EXCEEDS_EDGE"
                if units is not None and bid is not None and ask is not None
                else "INCOMPLETE_EVIDENCE"
            )

    gross = candidate.get("gross_edge")
    net = candidate.get("net_edge")
    conservative = candidate.get("conservative_net_edge")
    forecast = candidate.get("forecast_range")
    if gross is not None:
        if forecast is None or reference is None or units is None or currency is None:
            fail()
        else:
            direction = 1 if candidate.get("side") == "BUY" else -1
            mine = _round(
                (Decimal(forecast["expected"]) - reference) * direction * units,
                currency,
                decimal.ROUND_FLOOR,
            )
            if mine != Decimal(gross["amount"]):
                fail()
    if net is not None and (
        gross is None or total is None or Decimal(net["amount"]) != Decimal(gross["amount"]) - total
    ):
        fail()
    if conservative is not None and (
        net is None or Decimal(conservative["amount"]) > Decimal(net["amount"])
    ):
        fail()

    scored = candidate.get("opportunity_score")
    if scored is not None:
        # The score is redone from the record: the worst scenario is the adverse one, and the
        # figure is the conservative edge scaled by confidence and by the liquidity left.
        sizes = [Decimal(quote[name]) for name in ("bid_size", "ask_size") if quote.get(name)]
        confidence = candidate.get("confidence")
        if (
            not policy.scored
            or conservative is None
            or reference is None
            or units is None
            or quantity is None
            or confidence is None
            or len(sizes) != 2
        ):
            fail()
        else:
            notional = reference * units
            share = (quantity / min(sizes)).quantize(Decimal("1e-6"), rounding=decimal.ROUND_UP)
            headroom = max(
                Decimal(0),
                1
                - (share / policy.max_participation).quantize(
                    Decimal("1e-6"), rounding=decimal.ROUND_CEILING
                ),
            )
            rate = (Decimal(conservative["amount"]) / notional).quantize(
                Decimal("1e-10"), rounding=decimal.ROUND_FLOOR
            )
            mine = rate
            if rate > 0:
                mine = (rate * Decimal(confidence) * headroom).quantize(
                    Decimal("1e-10"), rounding=decimal.ROUND_FLOOR
                )
            by_name = {s.get("name"): s for s in scored.get("scenarios") or []}
            if (
                Decimal(scored["score"]) != mine
                or Decimal(scored["liquidity_headroom"]) != headroom
                or Decimal(scored["confidence"]) != Decimal(confidence)
                or set(by_name) != {"ADVERSE", "EXPECTED", "FAVOURABLE"}
                or net is None
                or Decimal(by_name["EXPECTED"]["net_edge"]["amount"]) != Decimal(net["amount"])
                or Decimal(by_name["ADVERSE"]["net_edge"]["amount"]) > Decimal(net["amount"])
                or Decimal(by_name["FAVOURABLE"]["net_edge"]["amount"]) < Decimal(net["amount"])
            ):
                fail()

    reasons = list(candidate.get("reason_codes") or [])
    if candidate.get("decision_code") != "PROPOSED":
        # A decision not to trade is sound as long as it says why.
        if not reasons or "OK" in reasons or candidate.get("decision_reason") != reasons[0]:
            fail()
        return found

    # A proposal has to stand on complete, current evidence.
    if reasons != ["OK"] or candidate.get("absences"):
        fail()
    if candidate.get("eligibility_status") != "ELIGIBLE":
        fail("INELIGIBLE")
    # An order the venue would not take, or a sale of more than is held, is not proposed.
    limits = candidate.get("venue_precision") or {}
    lot, least, least_value = (limits.get(n) for n in ("lot_size", "min_quantity", "min_notional"))
    held = candidate.get("available_quantity")
    selling = candidate.get("side") == "SELL" and not candidate.get("short_sale")
    if (
        candidate.get("size_breaches")
        or quantity is None
        or (lot is not None and quantity % Decimal(lot) != 0)
        or (least is not None and quantity < Decimal(least))
        or (
            least_value is not None
            and (reference is None or units is None or reference * units < Decimal(least_value))
        )
        or (selling and held is not None and quantity > Decimal(held))
        or (selling and held is None and policy.inventory_required)
    ):
        fail("INELIGIBLE")
    if policy.scored and policy.edge_required and scored is None:
        fail()
    settles_in = candidate.get("settlement_currency")
    if settles_in is None:
        if policy.settlement_required:
            fail()
    elif settles_in != currency and (
        not candidate.get("fx_quote") or cost is None or Decimal(cost.get("fx") or 0) <= 0
    ):
        fail()
    if _time(candidate["expiry_time"]) <= now:
        fail("EXPIRED")
    if not quote.get("as_of") or now - _time(quote["as_of"]) > timedelta(
        seconds=policy.max_quote_age_seconds
    ):
        fail("STALE_DATA")
    if total is None or reference is None or units is None or currency is None:
        fail()
        return found
    sizes = [Decimal(quote[name]) for name in ("bid_size", "ask_size") if quote.get(name)]
    if len(sizes) != 2 or quantity is None or quantity > min(sizes) * policy.max_participation:
        fail("RISK_LIMIT")
    notional = reference * units
    if policy.edge_required:
        threshold = _round(notional * policy.min_net_edge_rate, currency, decimal.ROUND_UP)
        if conservative is None or Decimal(conservative["amount"]) < threshold:
            fail("COST_EXCEEDS_EDGE")
        confidence = candidate.get("confidence")
        if confidence is None or Decimal(confidence) < policy.min_confidence:
            fail("LOW_CONFIDENCE")
    elif total > notional * policy.max_cost_rate:
        fail("COST_EXCEEDS_EDGE")
    return found


def attest(candidate: Mapping[str, Any], policy: VoroPolicy, now: datetime) -> dict[str, Any]:
    """Wire form of ``ValidationAttestation`` for this candidate."""
    try:
        findings = _findings(candidate, policy, now)
    except (KeyError, TypeError, ValueError, ArithmeticError):
        # A record the validator cannot even read is not sound.
        findings = ["INCOMPLETE_EVIDENCE"]
    expires = min(now + ATTESTATION_TTL, _time(str(candidate["expiry_time"])))
    return {
        "attestation_id": new_id("attestation"),
        "candidate_id": candidate["candidate_id"],
        "candidate_hash": candidate["candidate_hash"],
        "validator_identity": VALIDATOR_IDENTITY,
        "checklist_version": CHECKLIST_VERSION,
        "inputs_hash": sha256_hex(
            {
                "candidate_hash": candidate["candidate_hash"],
                "policy": policy.to_wire(),
                "checked_at": _stamp(now),
            }
        ),
        "result": "REJECTED" if findings else "ATTESTED",
        "reason_codes": findings or ["OK"],
        "attested_at": _stamp(now),
        "expires_at": _stamp(max(expires, now)),
    }
