"""What every request handler of the risk service works with: its database, its views of
the market and the ledger, its clock and signing key, and who the caller is allowed to be."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from aadhi_contracts import models
from aadhi_sdk.auth import Principal, TokenVerifier
from aadhi_sdk.db import Connection, Database, database_from_env
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN, PREFIXES
from aadhi_sdk.tokens import ServiceTokenClient, verifier_from_env
from fastapi import Depends, Request
from psycopg.types.json import Jsonb

from aadhi_risk.limits import (
    MAX_DEPTH_PARTICIPATION_PCT,
    MAX_OPEN_ORDERS_PER_INSTRUMENT,
    MAX_OPTION_SPREAD_PCT,
    MAX_ORDERS_PER_INSTRUMENT_PER_DAY,
    MAX_SPREAD_PCT,
    MAX_UNFILLED_ORDERS_PER_HOUR,
    MAX_VOLUME_PARTICIPATION_PCT,
)
from aadhi_risk.ports import (
    AuditTrail,
    DecisionRecord,
    HttpAuditTrail,
    HttpDecisionRecord,
    HttpMarketView,
    HttpPortfolioView,
    MarketView,
    PortfolioView,
    ServiceClient,
)
from aadhi_risk.signing import HaltSigner

__all__ = [
    "LIMIT_SETTERS",
    "OVERSEERS",
    "RISK_DAY_ZONE",
    "Risk",
    "RiskDep",
    "Settings",
    "decode_cursor",
    "encode_cursor",
    "queue_event",
    "require_id",
    "require_user",
    "sees_account",
]

SERVICE = "risk"
R = models.Role
OVERSEERS = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER, R.COMPLIANCE_OFFICER})
"""Roles that see every account of the workspace."""
LIMIT_SETTERS = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER})
"""Roles that set limits, approve mandates and lift halts. Never a service, never a model."""
RISK_DAY_ZONE = ZoneInfo("Asia/Kolkata")
"""The day a daily loss limit counts over starts at midnight in this zone."""

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)


def _secret(name: str) -> str | None:
    file = os.environ.get(f"{name}_FILE", "").strip()
    if file:
        return Path(file).read_text(encoding="utf-8").strip()
    return os.environ.get(name, "").strip() or None


@dataclass(frozen=True, slots=True)
class Settings:
    approval_ttl_seconds: int = 30
    """How long an approval may wait to be confirmed before it expires and holds nothing."""
    max_mandate_days: int = 366
    # Market conduct, per account and instrument (see ``limits.py``).
    max_open_orders_per_instrument: int = MAX_OPEN_ORDERS_PER_INSTRUMENT
    max_orders_per_instrument_per_day: int = MAX_ORDERS_PER_INSTRUMENT_PER_DAY
    max_unfilled_orders_per_hour: int = MAX_UNFILLED_ORDERS_PER_HOUR
    # Liquidity (see ``limits.py``).
    max_spread_pct: Decimal = MAX_SPREAD_PCT
    max_option_spread_pct: Decimal = MAX_OPTION_SPREAD_PCT
    max_depth_participation_pct: Decimal = MAX_DEPTH_PARTICIPATION_PCT
    max_volume_participation_pct: Decimal = MAX_VOLUME_PARTICIPATION_PCT
    require_liquidity_data: bool = False
    """Refuse an order that adds exposure when the feed gives no displayed size or volume.
    Off while the beta's simulated feeds do not all carry them; the gap is still recorded."""


class Risk:
    """Shared state of the service, built once in ``create_app``. Anything not configured
    is absent, and what needs it then refuses: nothing is assumed."""

    def __init__(
        self,
        *,
        database: Database | None,
        market: MarketView | None,
        portfolio: PortfolioView | None,
        signer: HaltSigner | None,
        verifier: TokenVerifier | None,
        record: DecisionRecord | None = None,
        audit: AuditTrail | None = None,
        clock: Clock = system_clock,
        settings: Settings | None = None,
    ) -> None:
        self.database = database
        self.market = market
        self.portfolio = portfolio
        self.signer = signer
        self.verifier = verifier
        self.record = record
        self.audit = audit
        self.clock = clock
        self.settings = settings or Settings()
        self.placed_up_to: dict[str, str] = {}
        """For each tenant, the last instrument the monitor looked up to place a position
        (``expiry.place``), so that ones nobody knows do not hold up the others."""

    @classmethod
    def from_env(cls) -> Risk:
        tokens = ServiceTokenClient.from_env(SERVICE)
        data_url = os.environ.get("AADHI_DATA_SERVICE_URL", "").strip()
        ledger_url = os.environ.get("AADHI_LEDGER_URL", "").strip()
        passport_url = os.environ.get("AADHI_PASSPORT_URL", "").strip()
        control_url = os.environ.get("AADHI_CONTROL_URL", "").strip()
        pem = _secret("AADHI_RISK_SIGNING_KEY")
        development = os.environ.get("AADHI_ENV", "development") in {"development", "test"}
        signer = HaltSigner.from_pem(pem) if pem else None
        if signer is None and development:
            signer = HaltSigner.ephemeral()
        return cls(
            database=database_from_env(SERVICE),
            market=HttpMarketView(data_url, tokens) if data_url and tokens else None,
            portfolio=HttpPortfolioView(ledger_url, tokens) if ledger_url and tokens else None,
            signer=signer,
            verifier=verifier_from_env(),
            record=HttpDecisionRecord(passport_url, tokens) if passport_url and tokens else None,
            audit=HttpAuditTrail(control_url, tokens) if control_url and tokens else None,
        )

    @property
    def db(self) -> Database:
        """The database, or 503: without it nothing can be decided, so nothing is allowed."""
        if self.database is None:
            raise ApiError.dependency_unavailable("The database")
        return self.database

    async def close(self) -> None:
        """Let go of the connections to the other services and to the database."""
        for port in (self.market, self.portfolio, self.record, self.audit):
            if isinstance(port, ServiceClient):
                await port.close()
        if self.database is not None:
            await self.database.close()

    async def ready(self) -> bool:
        if self.database is None or self.signer is None:
            return False
        if self.market is None or self.portfolio is None:
            return False
        return await self.database.ping()


def get_risk(request: Request) -> Risk:
    risk: Risk = request.app.state.risk
    return risk


RiskDep = Annotated[Risk, Depends(get_risk)]


# Who may do what -----------------------------------------------------------------------


def require_user(principal: Principal, *, mfa: bool = True) -> None:
    """A person, not a service. Limits, approvals and resumes are decided by people."""
    if principal.actor_type != "USER":
        raise ApiError.forbidden("This is decided by a person, not by a service.")
    if mfa and not principal.mfa:
        raise ApiError.mfa_required()


def sees_account(principal: Principal, account_id: str) -> bool:
    return principal.has_any_role(OVERSEERS) or principal.can_access_account(account_id)


def require_id(value: str, entity: str, what: str) -> str:
    """A path or body ID of the right kind, or 404 without saying which part was wrong."""
    if not ID_PATTERN.match(value) or not value.startswith(PREFIXES[entity] + "_"):
        raise ApiError.not_found(what)
    return value


# Paging --------------------------------------------------------------------------------


def encode_cursor(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> str | None:
    if not cursor:
        return None
    try:
        value = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError.validation("The cursor is not valid.") from exc
    if not ID_PATTERN.match(value):
        raise ApiError.validation("The cursor is not valid.")
    return value


# Events --------------------------------------------------------------------------------


async def queue_event(conn: Connection, envelope: models.EventEnvelope) -> None:
    """Write an event to the outbox, in the caller's transaction (ADR 0007)."""
    wire: dict[str, Any] = envelope.to_wire()
    await conn.execute(
        "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s)",
        [envelope.event_id, envelope.tenant_id, envelope.event_type, Jsonb(wire)],
    )
