"""The strategy registry: drafts, immutable versions, status.

A draft can be edited freely. A version cannot: it is the exact specification with its
hash, and it is what a backtest, a bot or an approval refers to. Any change is a new
version, and a new version sends the strategy back to DRAFT until it has been tested
again (Version 3.0 section 8.1).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

from aadhi_research.strategy import SDK_VERSION, templates
from aadhi_research.strategy.access import page, request_hash, require_read, require_write
from aadhi_research.strategy.as_code import as_code
from aadhi_research.strategy.compare import compare
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.drafter import DRAFTER, Draft, DraftRefused, draft
from aadhi_research.strategy.goal import cautions, combine
from aadhi_research.strategy.signing import VersionSigner, require_signed
from aadhi_research.strategy.spec import (
    SUPPORTED_KINDS,
    Issue,
    SpecError,
    StrategySpec,
    parse_spec,
    spec_hash,
)
from aadhi_research.strategy.store import IdempotencyMismatch, ResearchStore
from aadhi_research.strategy.sums import form_currency, in_currency

__all__ = ["StrategyService"]

S = models.StrategyStatus
_SUSPENDERS = frozenset({models.Role.RISK_OFFICER, models.Role.TENANT_ADMIN})
# Who reviews a strategy version in an organisation: the people who also set limits.
_REVIEWERS = _SUSPENDERS
NEEDS_SECOND_PERSON = (
    "In an organisation a strategy version is approved by a second person: a risk officer or "
    "workspace administrator who did not write it. Ask one of them to review this version, or "
    "have a workspace administrator give that role to a colleague."
)


def _authors(strategy: models.Strategy, version: models.StrategyVersion) -> set[str]:
    """Everyone who wrote this specification: the author of the version and of every other
    version of the strategy with the same hash. Having a colleague save one's own rules again
    does not make one an independent reviewer of them."""
    return {v.created_by for v in strategy.versions if v.spec_hash == version.spec_hash} | {version.created_by}  # fmt: skip


def _invalid(error: SpecError) -> ApiError:
    return ApiError.validation(
        "The strategy specification is not valid.",
        [models.FieldError(field=i.path, message=i.message, code=i.code) for i in error.issues],
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


class StrategyService:
    def __init__(
        self, store: ResearchStore, *, clock: Callable[[], datetime] = _utc_now,
        signer: VersionSigner | None = None,
    ) -> None:  # fmt: skip
        self._store = store
        self._clock = clock
        self._signer = signer

    # -- builder ------------------------------------------------------------------------

    def templates(self, principal: Principal) -> models.StrategyTemplateList:
        require_read(principal)
        return templates.list_templates()

    def _draft(self, text: str, kind: models.StrategyKind | None) -> Draft:
        try:
            return draft(text, kind)
        except DraftRefused as refused:
            raise ApiError.unsupported(str(refused)) from None

    def preview(self, principal: Principal, body: models.StrategyPreviewRequest) -> models.StrategyPreview:  # fmt: skip
        """Check a specification or a description. Saves nothing."""
        require_write(principal)
        raw, kind = body.spec, body.kind
        drafted = Draft()
        drafted_by = "client"
        if raw is None:
            if not body.natural_language:
                raise ApiError.validation("Give a specification or a description.")
            drafted = self._draft(body.natural_language, kind)
            raw, drafted_by = drafted.spec, DRAFTER
            kind = drafted.kind or kind
        stated = raw.get("goal") if raw is not None else None
        form = {k: v for k, v in body.goal.to_wire().items() if v is not None} if body.goal else {}
        if currency := form_currency(form):
            # "Budget 500" names no currency, so the one chosen in the form is meant.
            drafted.goal |= in_currency(drafted.sums, currency).goal
        words = {**drafted.goal, **(stated if isinstance(stated, dict) else {})}
        goal, differences = combine(form, words)

        def answer(issues: list[Issue], spec: StrategySpec | None = None) -> models.StrategyPreview:
            try:
                known = models.StrategyGoal.model_validate(goal)
            except ValueError:  # the specification's own goal is malformed: an issue says so
                known = None
            return models.StrategyPreview(
                valid=spec is not None and not issues, kind=spec.kind if spec else kind,
                spec=spec.to_wire() if spec and not issues else None,
                spec_hash=spec_hash(spec) if spec and not issues else None,
                summary=summarise(spec) if spec and not issues else None,
                code=as_code(spec) if spec and not issues else None,
                issues=[models.StrategyIssue(path=i.path, message=i.message, code=i.code) for i in issues],
                understood=drafted.understood, not_understood=drafted.not_understood, drafted_by=drafted_by,
                goal=known, cautions=cautions(spec) if spec else [],
            )  # fmt: skip

        if raw is None:
            return answer([Issue(path="natural_language", code="nothing_understood",
                                 message="Nothing in the text says when to buy. Try, for example: "
                                 "'Buy when the 20-day average crosses above the 50-day average, "
                                 "sell when it crosses below, stop loss 5%'.")])  # fmt: skip
        if goal:
            # Only a goal with all four values can bound anything, so only that one is kept.
            whole = len(goal) == len(models.StrategyGoal.model_fields)
            raw = {**raw, "goal": goal} if whole or stated is not None else raw
        try:
            spec = parse_spec(raw, kind=kind if "kind" not in raw else None)
        except SpecError as error:
            return answer([*differences, *error.issues])
        if kind is not None and spec.kind is not kind:
            return answer([Issue(path="kind", code="kind_mismatch",
                                 message=f"The specification is {spec.kind.value}, not {kind.value}.")])  # fmt: skip
        return answer(differences, spec)

    # -- registry -----------------------------------------------------------------------

    async def _replay(self, principal: Principal, key: str, digest: str) -> str | None:
        try:
            return await self._store.seen(principal.tenant_id, key, digest)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None

    async def create(self, principal: Principal, body: models.StrategyCreate, key: str) -> models.Strategy:  # fmt: skip
        require_write(principal)
        digest = request_hash("createStrategy", body.to_wire())
        if existing := await self._replay(principal, key, digest):
            return await self.get(principal, existing)
        if body.kind not in SUPPORTED_KINDS:
            raise ApiError.unsupported(f"{body.kind.value} strategies are not available in this release.")  # fmt: skip
        raw: dict[str, Any] | None = body.spec
        if raw is None and body.natural_language:
            drafted = self._draft(body.natural_language, body.kind)
            if drafted.spec is None or drafted.kind is not body.kind:
                raise ApiError.validation(
                    "The description could not be read as a " + body.kind.value + " strategy. "
                    "Use the preview to see what was understood."
                )
            raw = drafted.spec
            if len(drafted.goal) == len(models.StrategyGoal.model_fields):
                raw = {**raw, "goal": drafted.goal}
            elif drafted.sums.goal or drafted.sums.unread:
                # Limits a person wrote down are never dropped without a word.
                raise ApiError.validation(
                    "The description states money or a largest loss, but not everything a strategy "
                    "is held to: the market, the money and the largest loss. Use the preview to see "
                    "what was understood."
                )
        if raw is None:
            raw = templates.default_spec(body.kind)
        if raw is None:
            raise ApiError.validation("Give a specification or a description for this kind of strategy.")  # fmt: skip
        try:
            spec = parse_spec(raw, kind=body.kind)
        except SpecError as error:
            raise _invalid(error) from None
        strategy = models.Strategy(
            strategy_id=new_id("strategy"),
            tenant_id=principal.tenant_id,
            name=body.name.strip(),
            kind=body.kind,
            description=body.description,
            status=S.DRAFT,
            created_by=principal.subject,
            created_at=self._clock(),
            draft_spec=spec.to_wire(),
            summary=summarise(spec),
            versions=[],
        )
        await self._store.put_strategy(strategy)
        await self._store.remember(principal.tenant_id, key, digest, strategy.strategy_id)
        return strategy

    async def get(self, principal: Principal, strategy_id: str) -> models.Strategy:
        require_read(principal)
        strategy = await self._store.get_strategy(principal.tenant_id, strategy_id)
        if strategy is None:
            raise ApiError.not_found("Strategy")
        return strategy

    async def version_detail(self, principal: Principal, strategy_version_id: str) -> models.StrategyVersionDetail:  # fmt: skip
        require_read(principal)
        strategy, version, spec = await self.version(principal, strategy_version_id)
        return models.StrategyVersionDetail(
            strategy_id=strategy.strategy_id,
            name=strategy.name,
            kind=strategy.kind,
            status=strategy.status,
            version=version,
            summary=summarise(spec),
            code=as_code(spec),
        )

    async def list(self, principal: Principal, cursor: str | None, limit: int) -> models.StrategyPage:  # fmt: skip
        require_read(principal)
        found = await self._store.list_strategies(principal.tenant_id)
        items, following = page(found, [s.strategy_id for s in found], cursor, limit)
        return models.StrategyPage(items=items, next_cursor=following)

    async def create_version(
        self, principal: Principal, strategy_id: str, body: models.StrategyVersionCreate, key: str
    ) -> models.StrategyVersion:
        require_write(principal)
        request = request_hash("createStrategyVersion", strategy_id, body.to_wire())
        if existing := await self._replay(principal, key, request):
            found = await self._store.find_version(principal.tenant_id, existing)
            if found is not None:
                return found[1]
        strategy = await self.get(principal, strategy_id)
        try:
            spec = parse_spec(body.spec, kind=strategy.kind)
        except SpecError as error:
            raise _invalid(error) from None
        digest = spec_hash(spec)
        version = models.StrategyVersion(
            strategy_version_id=new_id("strategy_version"),
            strategy_id=strategy_id,
            version=len(strategy.versions) + 1,
            spec=spec.to_wire(),
            spec_hash=digest,
            sdk_version=SDK_VERSION,
            change_note=body.change_note,
            created_by=principal.subject,
            created_at=self._clock(),
        )

        def changed(current: models.Strategy) -> None:
            if current.versions and current.versions[-1].spec_hash == digest:
                raise ApiError.conflict("Nothing changed since the latest version.")

        changed(strategy)
        # Signed before it is kept: there is never a version here without its record.
        await self.require_signed(principal.tenant_id, version)

        def add(current: models.Strategy) -> models.Strategy:
            changed(current)  # another one may have been saved meanwhile
            version.version = len(current.versions) + 1
            current.versions = [*current.versions, version]
            current.draft_spec = spec.to_wire()
            current.summary = summarise(spec)
            if current.status is not S.SUSPENDED:
                # A changed strategy has no evidence yet, whatever the old version had.
                current.status = S.DRAFT
            return current

        if await self._store.change_strategy(principal.tenant_id, strategy_id, add) is None:
            raise ApiError.not_found("Strategy")
        await self._store.remember(principal.tenant_id, key, request, version.strategy_version_id)
        return version

    async def require_signed(self, tenant_id: str, version: models.StrategyVersion) -> None:
        """Raise ``ApiError`` unless ``version`` is what was signed when it was saved. A version
        from before versions were signed is signed the first time it is asked about."""
        await require_signed(self._signer, tenant_id, version)

    async def suspend(self, principal: Principal, strategy_id: str) -> models.Strategy:
        strategy = await self.get(principal, strategy_id)
        if principal.actor_type != "USER" or not (
            principal.subject == strategy.created_by or principal.has_any_role(_SUSPENDERS)
        ):
            raise ApiError.forbidden("Only its author, a risk officer or an administrator can suspend a strategy.")  # fmt: skip

        def stop(current: models.Strategy) -> models.Strategy:
            current.status = S.SUSPENDED
            return current

        changed = await self._store.change_strategy(principal.tenant_id, strategy_id, stop)
        assert changed is not None
        return changed

    async def decide(
        self, principal: Principal, strategy_version_id: str, body: models.StrategyVersionDecision
    ) -> models.Strategy:
        """Approve or reject one version (Version 3.0 section 8.1, step 7).

        The decision names the hash the reviewer looked at and is made once. In an
        organisation the reviewer is a second person. A personal workspace has one person,
        who reviews their own version; the record says that it was not independent.
        """
        require_read(principal)
        strategy, version, _ = await self.version(principal, strategy_version_id)
        if principal.actor_type != "USER":
            raise ApiError.forbidden("Only a person reviews a strategy version.")
        personal = models.Role.RETAIL_TRADER in principal.roles
        if personal:
            require_write(principal)
        elif not principal.has_any_role(_REVIEWERS) or principal.subject in _authors(strategy, version):  # fmt: skip
            raise ApiError.forbidden(NEEDS_SECOND_PERSON)
        if body.spec_hash != version.spec_hash:
            raise ApiError.conflict("The hash does not belong to this version. Read the version again and review what it says now.")  # fmt: skip
        approve = body.decision.value == "APPROVE"
        wanted = "APPROVED" if approve else "REJECTED"
        now = self._clock()

        def record(current: models.Strategy) -> models.Strategy:
            held = next(v for v in current.versions if v.strategy_version_id == strategy_version_id)  # fmt: skip
            if held.review is not None:
                if (
                    held.review.status.value == wanted
                    and held.review.decided_by == principal.subject
                ):
                    return current  # the same decision sent again
                raise ApiError.conflict(
                    f"This version was already {held.review.status.value.lower()}. A decision is made once; "
                    "save a new version to have it reviewed again."
                )
            if approve and current.status in (S.SUSPENDED, S.RETIRED):
                raise ApiError.conflict("A suspended strategy has no version approved.")
            held.review = models.StrategyVersionReview.model_validate(
                {"status": wanted, "spec_hash": held.spec_hash, "decided_by": principal.subject,
                 "decided_at": now, "independent": principal.subject not in _authors(current, held), "note": body.note}
            )  # fmt: skip
            if approve:
                current.current_version_id = held.strategy_version_id
            return current

        changed = await self._store.change_strategy(principal.tenant_id, strategy.strategy_id, record)  # fmt: skip
        assert changed is not None
        return changed

    async def roll_back(
        self, principal: Principal, strategy_id: str, body: models.StrategyRollback
    ) -> models.Strategy:
        """Make an approved version the current one. Nothing unapproved can be chosen."""
        strategy = await self.get(principal, strategy_id)
        if principal.actor_type != "USER" or not (
            principal.subject == strategy.created_by or principal.has_any_role(_REVIEWERS)
        ):
            raise ApiError.forbidden("Only its author, a risk officer or an administrator rolls a strategy back.")  # fmt: skip

        def choose(current: models.Strategy) -> models.Strategy:
            held = next((v for v in current.versions if v.strategy_version_id == body.strategy_version_id), None)  # fmt: skip
            if held is None:
                raise ApiError.not_found("Strategy version")
            if held.spec_hash != body.spec_hash:
                raise ApiError.conflict("The hash does not belong to this version.")
            if held.review is None or held.review.status.value != "APPROVED":
                raise ApiError.conflict("Only an approved version can be made current. This one was not approved.")  # fmt: skip
            current.current_version_id = held.strategy_version_id
            return current

        changed = await self._store.change_strategy(principal.tenant_id, strategy_id, choose)
        assert changed is not None
        return changed

    async def compare(
        self, principal: Principal, strategy_id: str, from_version_id: str, to_version_id: str
    ) -> models.StrategyVersionComparison:
        """Two versions of one strategy, the earlier and the later, set side by side."""
        require_read(principal)
        if from_version_id == to_version_id:
            raise ApiError.validation("Choose two different versions.")
        sides = []
        for version_id in (from_version_id, to_version_id):
            strategy, version, spec = await self.version(principal, version_id)
            if strategy.strategy_id != strategy_id:
                raise ApiError.not_found("Strategy version")
            sides.append((version, spec))
        tenant = principal.tenant_id
        return compare(
            strategy_id, sides[0], sides[1],
            await self._store.list_backtests(tenant, strategy_id),
            await self._store.list_evaluations(tenant, strategy_id),
        )  # fmt: skip

    # -- used by the backtester ----------------------------------------------------------

    async def version(
        self, principal: Principal, strategy_version_id: str
    ) -> tuple[models.Strategy, models.StrategyVersion, StrategySpec]:
        return await self.version_of(principal.tenant_id, strategy_version_id)

    async def version_of(
        self, tenant_id: str, strategy_version_id: str
    ) -> tuple[models.Strategy, models.StrategyVersion, StrategySpec]:
        """A version by its tenant, for code inside this service that acts for nobody."""
        found = await self._store.find_version(tenant_id, strategy_version_id)
        if found is None:
            raise ApiError.not_found("Strategy version")
        strategy, version = found
        if sha256_hex(version.spec) != version.spec_hash:
            # The stored specification no longer matches its hash. Never run it.
            raise ApiError.conflict("The strategy version failed its integrity check.")
        try:
            return strategy, version, parse_spec(version.spec)
        except SpecError as error:
            raise _invalid(error) from None

    async def lock_holdout(self, tenant_id: str, strategy_id: str, holdout_from: datetime) -> datetime:  # fmt: skip
        """Lock the held-out period. It can be made longer later, never shorter."""

        def lock(current: models.Strategy) -> models.Strategy:
            if current.holdout_from is None or holdout_from < current.holdout_from:
                current.holdout_from = holdout_from
            return current

        changed = await self._store.change_strategy(tenant_id, strategy_id, lock)
        assert changed is not None and changed.holdout_from is not None
        return changed.holdout_from

    async def mark_validated(self, tenant_id: str, strategy_id: str, strategy_version_id: str) -> None:  # fmt: skip
        """A draft whose latest version passed the research gate becomes VALIDATED."""

        def mark(current: models.Strategy) -> models.Strategy:
            latest = current.versions[-1].strategy_version_id if current.versions else None
            if current.status is S.DRAFT and latest == strategy_version_id:
                current.status = S.VALIDATED
            return current

        await self._store.change_strategy(tenant_id, strategy_id, mark)
