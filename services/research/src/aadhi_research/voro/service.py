"""VORO as a service: evaluate, validate, record, then answer.

The order matters. Every step is a signed Passport event before the next one happens, and
the evidence is stored and announced only after the last of them is signed. If the Passport
service cannot sign, the caller gets an error and no proposal exists.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final, Protocol

from aadhi_contracts import format_decimal, models
from aadhi_sdk import sharing
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.service import trace_id
from aadhi_sdk.tokens import service_scope

from aadhi_research.strategy.access import require_read
from aadhi_research.voro import snapshot, validator
from aadhi_research.voro.costs import ScheduleBook, basis_of
from aadhi_research.voro.engine import Evaluation, evaluate, wire_time
from aadhi_research.voro.intake import DUPLICATE, REPEATED, Intake, Outcome, reconcile
from aadhi_research.voro.policy import PolicyBook
from aadhi_research.voro.ports import (
    SIGNAL_OWNER,
    AccountPort,
    AccountsUnavailable,
    CandidateStore,
    IdempotencyMismatch,
    MarketPort,
    MarketUnavailable,
    PassportPort,
    PassportUnavailable,
)

__all__ = ["SUBMITTERS", "VoroService", "away", "plain_reason", "signal_key"]

PRODUCER: Final = "research"
A = models.AbsenceReason
SUBMITTERS: Final = frozenset({service_scope("research")})
"""Platform services that may submit an opportunity: the strategy runtime of this service."""
_OVERSIGHT: Final = frozenset(
    {models.Role.RISK_OFFICER, models.Role.COMPLIANCE_OFFICER, models.Role.TENANT_ADMIN}
)
_VERDICT_TEXT: Final = {
    "PROPOSED": "Proposed to risk. Nothing is approved until the risk service decides.",
    "NO_TRADE": "No trade.",
    "REJECTED": "Rejected.",
    "EXPIRED": "Expired before it could be evaluated.",
}
_REASON_TEXT: Final = {
    "EXPIRED": "the candidate expired",
    "INELIGIBLE": "the instrument or account is not eligible",
    "COST_EXCEEDS_EDGE": "after costs the estimated edge is below the required level",
    "LOW_CONFIDENCE": "confidence is too low or the forecast too uncertain",
    "STALE_DATA": "the market data was stale",
    "RISK_LIMIT": "the order is too large for the liquidity shown",
    "INCOMPLETE_EVIDENCE": "required evidence is missing",
    "LIVE_TRADING_DISABLED": "live trading is disabled",
}
_SIZE_TEXT: Final = {
    "LOT_SIZE": "the quantity is not a whole number of the venue's lots",
    "MIN_QUANTITY": "the quantity is below the venue's minimum",
    "MIN_NOTIONAL": "the order is worth less than the venue's minimum",
    "INVENTORY": "the account holds less than the sale needs",
}

log = logging.getLogger("aadhi.research.voro")
Record = dict[str, Any]
# Printed when the market data service has no name for a restricted provider.
UNNAMED_PROVIDER: Final = "exchange"


def away(what: str, reason: str) -> ApiError:
    """A service that did not answer. The reason also says which in the count of refusals."""
    error = ApiError.dependency_unavailable(what)
    error.reason_codes = [reason]
    return error


def signal_key(sub: models.OpportunitySubmission) -> str | None:
    """The name of the signal behind a submission, or None when the strategy gave it no ID.

    Two submissions with the same key are the same signal seen twice, whatever venue,
    quote, time or forecast they carry. Without a signal ID there is nothing to compare,
    and nothing is guessed from similar-looking numbers.
    """
    if not sub.source_signal_id:
        return None
    return sha256_hex(
        {
            "account_id": sub.account_id,
            "strategy_version": sub.strategy_version,
            "instrument_id": sub.instrument_id,
            "side": sub.side.value,
            "source_signal_id": sub.source_signal_id,
        }
    )


def _shown(record: Record) -> Record:
    """The record as it is answered: with the line it must carry when its figures were
    worked out from prices that are not for sharing."""
    candidate = record["candidate"]
    return {
        **record,
        "empty_fields": empty_fields(candidate),
        "sharing_notice": sharing.record_notice([candidate]),
    }


_FUNDING = ("funding_rate", "funding_interval_seconds")
_ONLY_WHEN_RESTRICTED = ("price_sources", "sharing_notice")


def empty_fields(candidate: Record) -> list[Record]:
    """Why each field without a value has none, but for those the record names itself. Worked
    out when it is read: what is hashed and signed stays as it was."""
    named = {a["field"] for a in candidate.get("absences") or []}
    funded = candidate.get("asset_class") == models.AssetClass.CRYPTO_DERIVATIVE.value
    found = []
    for name in models.OpportunityCandidate.model_fields:
        if candidate.get(name) is not None or name in named:
            continue
        other = name in _ONLY_WHEN_RESTRICTED or (name in _FUNDING and not funded)
        reason = A.NOT_APPLICABLE if other else A.NOT_PROVIDED
        found.append({"field": name, "reason": reason.value})
    return found


def plain_reason(candidate: Record) -> str:
    """A sentence built only from the recorded verdict, codes and absences."""
    text = _VERDICT_TEXT.get(str(candidate["decision_code"]), str(candidate["decision_code"]))
    reasons = [_REASON_TEXT.get(c, c) for c in candidate.get("reason_codes") or [] if c != "OK"]
    if reasons:
        text += f" Reason: {'; '.join(reasons)}."
    sizes = [_SIZE_TEXT.get(c, c) for c in candidate.get("size_breaches") or []]
    if sizes:
        text += f" Order size: {'; '.join(sizes)}."
    missing = [a["field"] for a in candidate.get("absences") or []]
    if missing:
        text += f" Missing: {', '.join(missing)}."
    return text


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PricingVersions(Protocol):
    """Which released cost schedule version prices a candidate (``releases.py``)."""

    async def version_for(self, tenant_id: str, venue_id: str, key: str) -> str | None: ...


class VoroService:
    def __init__(
        self,
        store: CandidateStore,
        passport: PassportPort,
        *,
        policies: PolicyBook | None = None,
        schedules: ScheduleBook | None = None,
        clock: Callable[[], datetime] = _utc_now,
        market: MarketPort | None = None,
        accounts: AccountPort | None = None,
        releases: PricingVersions | None = None,
    ) -> None:
        """With ``market``, VORO prices every candidate against the quote the market data
        service serves and ignores any quote the submitter sent. Without it, the
        submitter's quote is used.

        With ``accounts``, the currency an account settles in and the price of converting
        into it are what the ledger holds, and what the submitter said of them is ignored.

        With ``releases``, the cost schedule version that prices a candidate is the one a
        person's signed promotion put in force for its venue; a candidate in a canary's
        share gets the new version. Without it, the released default prices everything."""
        self._releases = releases
        self._store = store
        self._passport = passport
        self._market = market
        self._accounts = accounts
        self._policies = policies or PolicyBook()
        self._schedules = schedules or ScheduleBook()
        self._clock = clock
        self.intake = Intake(store, clock)

    @property
    def market(self) -> MarketPort | None:
        """The market data service this VORO prices against, if it has one."""
        return self._market

    # -- evaluate --------------------------------------------------------------------

    async def _book(self, tenant_id: str, venue_id: str, key: str) -> ScheduleBook:
        if self._releases is None:
            return self._schedules
        try:
            version = await self._releases.version_for(tenant_id, venue_id, key)
        except ApiError:
            raise
        except Exception:
            # Fail closed: without knowing which version is in force nothing is priced.
            log.exception("the model change registry did not answer")
            raise ApiError.dependency_unavailable("The model change registry") from None
        if version is None:
            return self._schedules
        pinned = self._schedules.pinned(venue_id, version)
        if pinned is None:
            # A version in force that this build does not hold is never substituted.
            raise ApiError.dependency_unavailable("The cost schedule in force")
        return pinned

    async def _instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        assert self._market is not None
        try:
            return await self._market.instrument(tenant_id, instrument_id)
        except MarketUnavailable as exc:
            # Fail closed: nothing is decided without knowing whose price it is and what
            # sizes the venue takes.
            log.warning("market data not available", extra={"fields": {"why": str(exc)}})
            raise away("Market data", "MARKET_DATA_UNAVAILABLE") from None

    async def _settlement(
        self, tenant_id: str, sub: models.OpportunitySubmission
    ) -> dict[str, Any]:
        """The account's own currency and the recorded rate into it. What is not known stays
        empty, and VORO then has no estimate."""
        assert self._accounts is not None
        try:
            held = await self._accounts.settlement(tenant_id, sub.account_id, sub.currency)
        except AccountsUnavailable as exc:
            # Fail closed, and record nothing: the caller may try again.
            log.warning("ledger not available", extra={"fields": {"why": str(exc)}})
            raise away("The ledger", "LEDGER_UNAVAILABLE") from None
        if held is None:
            return {"settlement_currency": None, "fx_quote": None}
        rate = held.rate if held.base_currency != sub.currency else None
        return {
            "settlement_currency": held.base_currency,
            "fx_quote": models.FxQuote.model_validate(
                {
                    "bid": rate.rate,
                    "ask": rate.rate,
                    "as_of": rate.as_of,
                    "basis": "RECORDED_RATE",
                    "fx_rate_id": rate.fx_rate_id,
                    "origin": rate.origin,
                    "stale": held.rate_stale,
                }
            )
            if rate is not None
            else None,
        }

    @staticmethod
    def _precision(
        instrument: models.Instrument | None, currency: str
    ) -> models.VenuePrecision | None:
        """The order sizes the market data service lists for the instrument. A minimum
        order value in another currency is not converted on a guess: it is left out."""
        if instrument is None:
            return None
        least = instrument.min_notional
        return models.VenuePrecision(
            lot_size=instrument.lot_size,
            min_quantity=instrument.min_quantity,
            min_notional=least.amount if least is not None and least.currency == currency else None,
        )

    def _price_sources(
        self,
        sub: models.OpportunitySubmission,
        served: models.QuoteSnapshot | None,
        instrument: models.Instrument | None,
    ) -> list[models.PriceSource] | None:
        """The provider of the served quote, when its prices are not open to share.

        The market data service is the authority. Until it serves a ``price_source`` of its
        own, the instrument's venue and the quote's kind of source say whose price it is."""
        kind = served.data_source if served is not None else None
        if kind is None or kind in sharing.OPEN_DATA_SOURCES:
            return None
        named = getattr(instrument, "price_source", None)
        if named is not None:
            return [models.PriceSource.model_validate(named.to_wire())]
        venue = instrument.venue if instrument is not None else sub.venue_id
        return [
            models.PriceSource.model_validate(
                {
                    "provider": sharing.PROVIDER_NAMES.get(venue, UNNAMED_PROVIDER),
                    "venue": venue,
                    "data_source": kind,
                    "sharing": sharing.NOT_FOR_SHARING,
                }
            )
        ]

    def _draft(
        self,
        tenant_id: str,
        sub: models.OpportunitySubmission,
        schedules: ScheduleBook,
        trades: models.BacktestTrades | None,
    ) -> tuple[Record, dict[str, Record]]:
        """The decision, and the frozen copy of what it was based on, by content hash."""
        now = self._clock()
        policy = self._policies.for_strategy(sub.strategy_version)
        candidate_id, decision_id = new_id("candidate"), new_id("decision")

        def decide(submission: models.OpportunitySubmission) -> Evaluation:
            return evaluate(
                submission,
                tenant_id=tenant_id,
                policy=policy,
                schedules=schedules,
                now=now,
                candidate_id=candidate_id,
                decision_id=decision_id,
                trace_id=trace_id() or "none",
            )

        # Once for what the copy says of the decision, and once more with the copy's name.
        # ``evaluate`` is pure, so nothing but that name differs.
        found = decide(sub)
        frozen = snapshot.freeze(
            sub,
            tenant_id=tenant_id,
            candidate_id=candidate_id,
            decision_id=decision_id,
            now=now,
            policy=policy,
            cost_schedule_version=found.cost.fee_schedule_version,
            absences=found.candidate["absences"],
            trades=trades,
        )
        evaluation = decide(sub.model_copy(update={"feature_snapshot_id": frozen.snapshot_id}))
        candidate = evaluation.candidate
        attestation = validator.attest(candidate, policy, now)
        final = dict(candidate)
        final["validator_result"] = attestation["result"]
        if candidate["decision_code"] == "PROPOSED" and attestation["result"] != "ATTESTED":
            # The validator's word is final: a proposal it does not attest is not proposed.
            final["decision_code"] = "REJECTED"
            final["reason_codes"] = list(attestation["reason_codes"])
            final["decision_reason"] = final["reason_codes"][0]
        uncertainty = None
        if candidate["net_edge"] and candidate["conservative_net_edge"]:
            uncertainty = format_decimal(
                Decimal(candidate["net_edge"]["amount"])
                - Decimal(candidate["conservative_net_edge"]["amount"])
            )
        return {
            "evaluated_at": wire_time(now),
            "candidate": candidate,
            "attestation": attestation,
            "final": final,
            "cost_estimate_ref": evaluation.cost.reference() if evaluation.cost.available else None,
            "uncertainty": uncertainty,
            "record": None,
        }, frozen.contents

    async def _record_in_passport(self, tenant_id: str, key: str, draft: Record) -> None:
        candidate, final = draft["candidate"], draft["final"]
        eligibility = str(candidate["eligibility_status"])
        steps: list[tuple[str, Record]] = [
            ("CANDIDATE_ADMITTED", candidate),
            (
                "ELIGIBILITY_CHECKED",
                {
                    "eligibility_status": eligibility,
                    "reason_codes": {"ELIGIBLE": ["OK"], "INELIGIBLE": ["INELIGIBLE"]}.get(
                        eligibility, ["INCOMPLETE_EVIDENCE"]
                    ),
                    "policy_version": candidate["policy_version"],
                },
            ),
            ("VALIDATION_ATTESTED", draft["attestation"]),
        ]
        if final["decision_code"] == "PROPOSED":
            steps.append(
                (
                    "PROPOSED",
                    {
                        "cost_estimate_ref": draft["cost_estimate_ref"],
                        "uncertainty": draft["uncertainty"],
                    },
                )
            )
        else:
            steps.append(
                (
                    "DECISION_MADE",
                    {
                        "decision_code": final["decision_code"],
                        "reason_codes": final["reason_codes"],
                        "decided_by": candidate["policy_version"],
                    },
                )
            )
        stem = hashlib.sha256(key.encode()).hexdigest()
        when = datetime.fromisoformat(draft["evaluated_at"].replace("Z", "+00:00"))
        for number, (event_type, payload) in enumerate(steps):
            await self._passport.append(
                tenant_id,
                decision_id=str(candidate["decision_id"]),
                event_type=event_type,
                event_time=when,
                payload=payload,
                idempotency_key=f"{stem}-{number}",
            )

    def _envelopes(self, tenant_id: str, draft: Record) -> list[Record]:
        final = models.OpportunityCandidate.model_validate(draft["final"])
        attestation = models.ValidationAttestation.model_validate(draft["attestation"])
        correlation = final.decision_id
        envelopes = [
            new_event(
                "opportunity.candidate/v1", final, producer=PRODUCER, correlation_id=correlation,
                sequence=0, tenant_id=tenant_id, simulated=True,
            ),
            new_event(
                "validation.attested/v1", attestation, producer=PRODUCER, correlation_id=correlation,
                sequence=0, tenant_id=tenant_id,
            ),
        ]  # fmt: skip
        if final.decision_code is not models.DecisionCode.PROPOSED:
            envelopes.append(
                new_event(
                    "decision.abstained/v1",
                    final,
                    producer=PRODUCER,
                    correlation_id=correlation,
                    sequence=1,
                    tenant_id=tenant_id,
                    simulated=True,
                )
            )
        return [envelope.to_wire() for envelope in envelopes]

    async def submit(
        self,
        principal: Principal,
        sub: models.OpportunitySubmission,
        idempotency_key: str,
    ) -> Record:
        if principal.actor_type != "SERVICE" or principal.scopes.isdisjoint(SUBMITTERS):
            raise ApiError.forbidden("Only the strategy runtime may submit an opportunity.")
        async with self.intake.input(principal.tenant_id) as outcome:
            return await self.evaluate(principal.tenant_id, sub, idempotency_key, outcome)

    async def evaluate(
        self,
        tenant_id: str,
        sub: models.OpportunitySubmission,
        idempotency_key: str,
        outcome: Outcome,
        *,
        prepare: Callable[[models.OpportunitySubmission], models.OpportunitySubmission]
        | None = None,
        trades: models.BacktestTrades | None = None,
    ) -> Record:
        """One input that has been counted, from its price to its recorded decision.

        ``prepare`` completes the submission once the served quote is in it. The signal
        route uses it to add the forecast derived from stored evidence (``signals.py``), and
        gives the ``trades`` it was derived from, to be frozen with the rest."""
        request_hash = sha256_hex(sub.model_dump(mode="json"))
        if self._market is not None:
            try:
                served = await self._market.quote(tenant_id, sub.instrument_id)
            except MarketUnavailable as exc:
                # Fail closed, and record nothing: the caller may try again.
                log.warning("market data not available", extra={"fields": {"why": str(exc)}})
                raise away("Market data", "MARKET_DATA_UNAVAILABLE") from None
            # No quote served means no quote: VORO then declines for incomplete evidence.
            # Where the price came from is what the market data service says, never what
            # the submitter says.
            # The same goes for the order sizes the venue takes.
            instrument = await self._instrument(tenant_id, sub.instrument_id)
            sub = sub.model_copy(
                update={
                    "quote": served,
                    "price_sources": self._price_sources(sub, served, instrument),
                    "venue_precision": self._precision(instrument, sub.currency),
                }
            )
        if self._accounts is not None:
            sub = sub.model_copy(update=await self._settlement(tenant_id, sub))
        if prepare is not None:
            sub = prepare(sub)
        schedules = await self._book(tenant_id, sub.venue_id, idempotency_key)
        made, frozen = self._draft(tenant_id, sub, schedules, trades)
        try:
            draft = await self._store.begin(
                tenant_id,
                idempotency_key,
                request_hash,
                made,
                signal_key=signal_key(sub),
                frozen=frozen,
            )
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        # A repeat of a signal already submitted is answered with that first decision. If
        # the first one stopped midway, this request carries it to its end; either way
        # there is one candidate, one decision and one set of Passport events per signal.
        owner = draft.pop(SIGNAL_OWNER, None)
        duplicate = owner is not None
        if duplicate:
            idempotency_key = str(owner)
            log.info("duplicate signal", extra={"fields": {"signal": sub.source_signal_id}})
        if draft["record"] is not None:
            outcome.counted = DUPLICATE if duplicate else REPEATED
            return {**_shown(draft["record"]), "duplicate": duplicate}
        try:
            await self._record_in_passport(tenant_id, idempotency_key, draft)
        except PassportUnavailable as exc:
            # Fail closed. The draft is kept, so a retry with the same key continues it.
            log.warning("passport did not sign", extra={"fields": {"why": str(exc)}})
            raise away("The Passport service", "PASSPORT_UNAVAILABLE") from None
        record = {
            "candidate": draft["final"],
            "attestation": draft["attestation"],
            "risk_decision": None,
            "plain_reason": plain_reason(draft["final"]),
            "cost_basis": basis_of(
                str(draft["final"]["venue_ids"][0]), draft["final"].get("assumptions_id")
            ),
            "simulated": True,
        }
        outcome.storing = True
        first = await self._store.complete(
            tenant_id, idempotency_key, record, self._envelopes(tenant_id, draft),
            day=self.intake.today(),
        )  # fmt: skip
        if not first:  # two requests for one decision finished together
            outcome.counted = DUPLICATE if duplicate else REPEATED
        return {**_shown(record), "duplicate": duplicate}

    # -- read ------------------------------------------------------------------------

    @staticmethod
    def _sees_every_account(principal: Principal) -> bool:
        return principal.actor_type == "SERVICE" or principal.has_any_role(_OVERSIGHT)

    async def _readable(self, principal: Principal, candidate_id: str) -> Record:
        """The stored record, for somebody who may see its account."""
        record = await self._store.get(principal.tenant_id, candidate_id)
        if record is None:
            raise ApiError.not_found("Opportunity")
        account = str(record["candidate"]["account_scope"])
        if not self._sees_every_account(principal) and not principal.can_access_account(account):
            raise ApiError.forbidden("This opportunity belongs to an account you cannot see.")
        return record

    async def frozen(self, principal: Principal, candidate_id: str) -> Record:
        """The frozen copy of what a decision was based on, checked against its signed record.

        It holds tested trades, so a service needs what it needs to read those of a backtest."""
        if principal.actor_type == "SERVICE":
            require_read(principal)
        candidate = (await self._readable(principal, candidate_id))["candidate"]
        snapshot_id = candidate.get("feature_snapshot_id")
        own = snapshot.content_hash_of(snapshot_id)
        if own is None:
            # Decided by a release that kept no copies. Nothing is put together afterwards.
            raise ApiError.not_found("A frozen copy for this opportunity")
        tenant_id = principal.tenant_id
        copy = await self._store.frozen(tenant_id, own)
        tested = (copy or {}).get("tested_trades_hash")
        trades = await self._store.frozen(tenant_id, str(tested)) if tested else None
        if copy is None or (tested and trades is None):
            log.error("a frozen copy is gone", extra={"fields": {"candidate_id": candidate_id}})
            raise ApiError.conflict("The frozen copy this decision names is not there.")
        try:
            signed = await self._passport.admitted(tenant_id, str(candidate["decision_id"]))
        except PassportUnavailable as exc:
            log.warning("passport not read", extra={"fields": {"why": str(exc)}})
            raise ApiError.dependency_unavailable("The Passport service") from None
        checks = snapshot.check(str(snapshot_id), copy, trades, signed)
        return {
            "feature_snapshot_id": snapshot_id,
            "candidate_id": candidate["candidate_id"],
            "decision_id": candidate["decision_id"],
            "snapshot": copy,
            "tested_trades": trades,
            "checks": checks,
            "intact": all(c["result"] != "FAILED" for c in checks),
            "sharing_notice": sharing.record_notice([copy, trades])
            or (trades or {}).get("sharing_notice"),
            "simulated": True,
        }

    async def evidence(self, principal: Principal, candidate_id: str) -> Record:
        record = await self._readable(principal, candidate_id)
        candidate = record["candidate"]
        if candidate["decision_code"] == "PROPOSED":
            # Risk decides later and in its own service; only its signed word is shown. When
            # that cannot be read the answer is an error, not "risk has not decided".
            try:
                decided = await self._passport.risk_decision(
                    principal.tenant_id, str(candidate["decision_id"])
                )
            except PassportUnavailable as exc:
                log.warning("passport not read", extra={"fields": {"why": str(exc)}})
                raise ApiError.dependency_unavailable("The Passport service") from None
            record = {**record, "risk_decision": decided}
        return _shown(record)

    async def intake_report(self, principal: Principal) -> models.OpportunityIntake:
        if not self._sees_every_account(principal):
            raise ApiError.forbidden("The counts cover every account of the organisation.")
        counts, stored = await self._store.counts(principal.tenant_id)
        return models.OpportunityIntake.model_validate(reconcile(counts, stored, self._clock()))

    async def opportunities(
        self,
        principal: Principal,
        *,
        account_id: str | None,
        decision_code: str | None,
        cursor: str | None,
        limit: int,
    ) -> Record:
        everything = self._sees_every_account(principal)
        if account_id is not None:
            if not everything and not principal.can_access_account(account_id):
                raise ApiError.forbidden("You cannot see this account.")
            accounts: frozenset[str] | None = frozenset({account_id})
        else:
            accounts = None if everything else principal.account_ids
        try:
            records, next_cursor = await self._store.page(
                principal.tenant_id,
                account_ids=accounts,
                decision_code=decision_code,
                cursor=cursor,
                limit=limit,
            )
        except ValueError:
            raise ApiError.validation("The cursor is not valid.") from None
        return {"items": [record["candidate"] for record in records], "next_cursor": next_cursor}
