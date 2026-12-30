"""The AI gateway: one run of one agent, from the request to the stored result.

The order of a run is the design:

1. Who may ask is decided from the token, before anything is read.
2. The agent's records are collected by fixed code, with the caller's own token.
3. Incoming text is screened, the prompt is built and hashed.
4. For an outside model, the most the call can cost is set aside from the workspace's
   tokens and the platform's monthly budget. If either does not allow it, no call is made.
5. The model answers once, within the agent's timeout.
6. The answer is checked (``aadhi_assistant.guard``). What fails is not shown.
7. The run is stored with its sources and trace, whatever happened.

A run never changes anything outside this service's own tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

import httpx
from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN, new_id
from aadhi_sdk.money import Rounding, divide, to_wire
from aadhi_sdk.service import trace_id

from aadhi_assistant.agents import AGENTS, Agent, system_prompt
from aadhi_assistant.evidence import Evidence, Reader
from aadhi_assistant.guard import (
    WITHHELD_TEXT,
    OutputRejected,
    check_output,
    output_schema,
    reads_like_an_instruction,
)
from aadhi_assistant.next_steps import next_steps
from aadhi_assistant.providers import (
    ModelDeclined,
    ModelFailure,
    ModelRequest,
    ModelTimeout,
    ModelUnavailable,
    Provider,
    canonical_draft,
)
from aadhi_assistant.settings import BUDGET_CURRENCY, GatewaySettings
from aadhi_assistant.store import IdempotencyMismatch, Reservation, Spent, Store

__all__ = ["NOTICE", "AssistantService"]

log = logging.getLogger("aadhi.assistant")
NOTICE: Final = (
    "Written from the records listed, in simulation. It is not advice and it places no "
    "order. A statement marked unsourced is not a fact."
)
_OVERSIGHT: Final = frozenset(
    {models.Role.RISK_OFFICER, models.Role.COMPLIANCE_OFFICER, models.Role.TENANT_ADMIN}
)
_SUBJECT_FIELD: Final = {
    "ACCOUNT": "account_id",
    "DECISION": "decision_id",
    "INSTRUMENT": "instrument_id",
}
_MILLION: Final = Decimal(1_000_000)
Run = dict[str, Any]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _month(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m")


def _money(amount: Decimal) -> dict[str, str]:
    return {"amount": to_wire(amount), "currency": BUDGET_CURRENCY}


class AssistantService:
    def __init__(
        self,
        store: Store,
        provider: Provider,
        clients: Mapping[str, httpx.AsyncClient],
        settings: GatewaySettings,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._provider = provider
        self._clients = clients
        self._settings = settings
        self._clock = clock
        if provider.kind == "EXTERNAL" and settings.external is None:
            # However the service was put together, an outside model without a key, a
            # budget and prices is a mistake, not a mode.
            raise RuntimeError("an outside model needs a key, a monthly budget and prices")

    # -- who may ask -------------------------------------------------------------------

    @staticmethod
    def _person(principal: Principal) -> None:
        if principal.actor_type != "USER":
            # A service that asked would lend the assistant its own wider reach.
            raise ApiError.forbidden("The assistant answers people, not services.")

    @staticmethod
    def _may_see(principal: Principal, account: str | None, requested_by: str | None) -> bool:
        if principal.has_any_role(_OVERSIGHT):
            return True
        if account is not None:
            return principal.can_access_account(account)
        return requested_by is None or requested_by == principal.subject

    # -- reading -----------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        external = self._settings.external
        return {
            "provider": self._provider.kind,
            "model": self._provider.model,
            "external_calls_enabled": self._provider.kind == "EXTERNAL",
            "reason": self._settings.reason,
            "monthly_budget": _money(external.monthly_budget) if external else None,
        }

    def agents(self, principal: Principal) -> dict[str, Any]:
        self._person(principal)
        return {"status": self.status(), "items": [agent.to_wire() for agent in AGENTS.values()]}

    async def next_steps(
        self, principal: Principal, authorization: str, account_id: str | None
    ) -> dict[str, Any]:
        """What holds this person up and what to do about it, by fixed rules (ADR 0093). No
        model is asked and nothing is stored."""
        self._person(principal)
        if account_id is not None:
            if not ID_PATTERN.match(account_id):
                raise ApiError.not_found("Account")
            if not self._may_see(principal, account_id, None):
                raise ApiError.forbidden()
        reader = Reader(self._clients, authorization)
        return await next_steps(reader, principal, account_id, self._clock())

    async def get(self, principal: Principal, run_id: str) -> Run:
        self._person(principal)
        run = await self._store.get(principal.tenant_id, run_id)
        if run is None:
            raise ApiError.not_found("Run")
        if not self._may_see(principal, run.get("account_scope"), run["requested_by"]):
            raise ApiError.forbidden("This run is about an account you cannot see.")
        return self._public(run)

    async def usage(self, principal: Principal) -> dict[str, Any]:
        self._person(principal)
        if not principal.has_any_role(_OVERSIGHT):
            raise ApiError.forbidden()
        month = _month(self._clock())
        used = await self._store.usage(principal.tenant_id, month)
        limit = self._settings.tenant_monthly_tokens
        taken = used.input_tokens + used.output_tokens + used.reserved_tokens
        external = self._provider.kind == "EXTERNAL"
        return {
            "month": month,
            "runs": used.runs,
            "input_tokens": used.input_tokens,
            "output_tokens": used.output_tokens,
            "cost": _money(used.cost) if external or used.cost else None,
            "token_limit": limit,
            "tokens_remaining": max(limit - taken, 0),
            "external_calls_enabled": external,
        }

    @staticmethod
    def _public(run: Run) -> Run:
        return {key: value for key, value in run.items() if key != "account_scope"}

    # -- a run -------------------------------------------------------------------------

    def _subject(self, agent: Agent, body: models.AssistantRunRequest) -> str:
        wanted = _SUBJECT_FIELD[agent.subject]
        given = {
            name: getattr(body, name) for name in _SUBJECT_FIELD.values() if getattr(body, name)
        }
        if set(given) != {wanted}:
            raise ApiError.validation(
                f"{agent.agent_id} works on one {agent.subject.lower()}: give {wanted} and no "
                "other subject."
            )
        return str(given[wanted])

    def _cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        external = self._settings.external
        if external is None:
            return Decimal(0)
        raw = (
            input_tokens * external.input_price_per_million
            + output_tokens * external.output_price_per_million
        )
        return divide(raw, _MILLION, 8, Rounding.UP)

    async def create(
        self,
        principal: Principal,
        authorization: str,
        body: models.AssistantRunRequest,
        idempotency_key: str,
    ) -> Run:
        self._person(principal)
        agent = AGENTS[body.agent_id.value]
        subject_id = self._subject(agent, body)
        if agent.subject == "ACCOUNT" and not self._may_see(principal, subject_id, None):
            raise ApiError.forbidden("This account is not one of yours.")
        tenant_id = principal.tenant_id
        request_hash = sha256_hex(body.model_dump(mode="json"))
        try:
            existing = await self._store.find(tenant_id, idempotency_key, request_hash)
        except IdempotencyMismatch:
            raise ApiError.idempotency_conflict() from None
        if existing is not None:
            if not self._may_see(
                principal, existing.get("account_scope"), existing["requested_by"]
            ):
                raise ApiError.forbidden("This run is about an account you cannot see.")
            return self._public(existing)

        started = self._clock()
        since = started - timedelta(seconds=60)
        if (
            await self._store.recent(tenant_id, principal.subject, since)
            >= self._settings.runs_per_minute
        ):
            raise ApiError.rate_limited(60)

        evidence = Evidence(self._clock)
        await agent.collect(Reader(self._clients, authorization), evidence, subject_id)
        if not self._may_see(principal, evidence.account_scope, None):
            raise ApiError.forbidden("This is about an account you cannot see.")

        question = " ".join(body.question.split()) if body.question else None
        question_flagged = bool(question) and reads_like_an_instruction(question or "")
        draft = canonical_draft([statement.to_draft() for statement in agent.draft(evidence)])
        system = system_prompt(agent)
        schema = output_schema(agent.kinds, agent.plan_targets)
        prompt = json.dumps(
            {
                "agent": agent.agent_id,
                "subject": {_SUBJECT_FIELD[agent.subject]: subject_id},
                "question": WITHHELD_TEXT if question_flagged else question,
                "records": [
                    {"id": s.source_id, "title": s.title, "fields": dict(s.fields)}
                    for s in evidence.sources
                ],
                "records_that_could_not_be_read": [a["operation"] for a in evidence.absences],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        request = ModelRequest(
            system, prompt, schema, agent.max_output_tokens, float(agent.timeout_seconds), draft
        )
        run: Run = {
            "run_id": new_id("assistant_run"),
            "agent_id": agent.agent_id,
            "agent_version": agent.version,
            "status": "COMPLETED",
            "status_detail": None,
            "account_id": body.account_id,
            "decision_id": body.decision_id,
            "instrument_id": body.instrument_id,
            "question": question,
            "statements": [],
            "sources": [source.to_wire() for source in evidence.sources],
            "withheld": [],
            "absences": evidence.absences,
            "injection_suspected": question_flagged or evidence.text_withheld,
            "provider": self._provider.kind,
            "model": self._provider.model,
            "usage": {"input_tokens": 0, "output_tokens": 0, "cost": None},
            "trace": {
                "trace_id": trace_id() or new_id("event"),
                "prompt_sha256": sha256_hex({"system": system, "prompt": prompt, "schema": schema}),
                "output_sha256": None,
                "latency_ms": 0,
                "provider_request_id": None,
            },
            "requested_by": principal.subject,
            "created_at": _stamp(started),
            "notice": NOTICE,
            "simulated": True,
        }

        reservation = Reservation(_month(started))
        spent = Spent()
        external = self._provider.kind == "EXTERNAL"
        refused: str | None = None
        if external:
            # A token is at least one byte, so the bytes sent bound the tokens billed.
            ceiling = len((system + prompt + json.dumps(schema)).encode())
            if ceiling > agent.max_input_tokens * 4:
                refused = "The records are larger than this agent's input budget."
            else:
                reservation = Reservation(
                    reservation.month,
                    ceiling + agent.max_output_tokens,
                    self._cost(ceiling, agent.max_output_tokens),
                )
                assert self._settings.external is not None
                short = await self._store.reserve(
                    tenant_id, reservation,
                    token_limit=self._settings.tenant_monthly_tokens,
                    budget=self._settings.external.monthly_budget,
                )  # fmt: skip
                if short is not None:
                    reservation = Reservation(reservation.month)
                    refused = (
                        "This workspace has used its tokens for the month."
                        if short == "WORKSPACE"
                        else "The platform's monthly AI budget does not allow another call."
                    )
        if refused is not None:
            run["status"], run["status_detail"] = "BUDGET_EXCEEDED", refused
        else:
            spent = await self._ask(agent, request, evidence, run, reservation)
        if external:
            run["usage"] = {
                "input_tokens": spent.input_tokens,
                "output_tokens": spent.output_tokens,
                "cost": _money(spent.cost),
            }
        kept = await self._store.save(
            tenant_id, idempotency_key, request_hash, run,
            account_scope=evidence.account_scope, created_at=started,
            reservation=reservation, spent=spent,
        )  # fmt: skip
        return self._public(kept)

    async def _ask(
        self, agent: Agent, request: ModelRequest, evidence: Evidence, run: Run,
        reservation: Reservation,
    ) -> Spent:  # fmt: skip
        """Call the model once and put what may be shown into ``run``. Returns what the
        call cost. Nothing a model does or fails to do raises out of here."""
        began = time.perf_counter()
        in_tokens = out_tokens = 0
        unknown_cost = False
        try:
            async with asyncio.timeout(agent.timeout_seconds):
                response = await self._provider.complete(request)
            in_tokens, out_tokens = response.input_tokens, response.output_tokens
            run["trace"]["output_sha256"] = sha256_hex(response.text)
            run["trace"]["provider_request_id"] = response.request_id
            checked = check_output(
                response.text, kinds=agent.kinds, plan_targets=agent.plan_targets,
                sources=evidence.sources,
            )  # fmt: skip
            run["statements"] = [statement.to_wire() for statement in checked.statements]
            run["withheld"] = [
                {"reason": reason, "count": count}
                for reason, count in sorted(checked.withheld.items())
            ]
        except OutputRejected as exc:
            run["status"], run["status_detail"] = "OUTPUT_REJECTED", str(exc)
        except (TimeoutError, ModelTimeout):
            # Whether the provider billed the attempt is not known. Count the most it can be.
            unknown_cost = True
            run["status"], run["status_detail"] = "TIMED_OUT", "The model did not answer in time."
        except ModelDeclined as exc:
            in_tokens, out_tokens = exc.input_tokens, exc.output_tokens
            run["status"], run["status_detail"] = "REFUSED", exc.detail
        except ModelUnavailable as exc:
            run["status"], run["status_detail"] = "MODEL_UNAVAILABLE", exc.detail
        except ModelFailure as exc:
            in_tokens, out_tokens = exc.input_tokens, exc.output_tokens
            run["status"], run["status_detail"] = "OUTPUT_REJECTED", exc.detail
        except Exception:
            log.exception("model provider failed")
            run["status"] = "MODEL_UNAVAILABLE"
            run["status_detail"] = "The model could not be used."
        run["trace"]["latency_ms"] = int((time.perf_counter() - began) * 1000)
        if unknown_cost:
            return Spent(reservation.tokens, 0, reservation.cost)
        return Spent(in_tokens, out_tokens, self._cost(in_tokens, out_tokens))
