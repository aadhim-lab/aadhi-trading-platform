"""Entry point of the passport service: ``uvicorn aadhi_passport.main:app``."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.db import database_from_env
from aadhi_sdk.outbox import OutboxTable, attach_relay, relay_from_env
from aadhi_sdk.service import create_service
from aadhi_sdk.tokens import verifier_from_env
from fastapi import FastAPI

from aadhi_passport import __version__, checker
from aadhi_passport.api import IDEMPOTENCY_EXEMPT, build_router
from aadhi_passport.audit import AuditTrail, audit_from_env
from aadhi_passport.keyhistory import attach_key_history
from aadhi_passport.keys import KeyRing, SigningKey, load_keys
from aadhi_passport.pgstore import PostgresPassportStore
from aadhi_passport.service import PassportService
from aadhi_passport.signer import Signer
from aadhi_passport.store import InMemoryPassportStore, PassportStore, UnavailableStore

SERVICE = "passport"
BRAND_FILE_ENV = "AADHI_BRAND_FILE"
OUTBOX: Final = OutboxTable(id_column="outbox_id", order_by="outbox_id")
_LOCAL_ENVIRONMENTS = {"development", "test"}


def _default_store() -> PassportStore:
    """PostgreSQL when ``AADHI_DATABASE_URL`` is set. Without it, memory is allowed in
    development and tests only; anywhere else the service refuses to keep evidence it
    would lose at the next restart."""
    database = database_from_env(SERVICE)
    if database is not None:
        return PostgresPassportStore(database)
    if os.environ.get("AADHI_ENV", "development") in _LOCAL_ENVIRONMENTS:
        return InMemoryPassportStore()
    return UnavailableStore()


def _load_brand() -> dict[str, Any]:
    """Name and legal notice for exports, from ``packages/brand/brand.json`` (rule 9)."""
    candidates = [os.environ.get(BRAND_FILE_ENV, "")]
    candidates += [str(parent / "packages/brand/brand.json") for parent in Path(__file__).parents]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            loaded = json.loads(Path(candidate).read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
    return {}


def create_app(
    *,
    store: PassportStore | None = None,
    signing_key: SigningKey | None = None,
    keys: KeyRing | None = None,
    token_verifier: TokenVerifier | None = None,
    clock: Callable[[], datetime] | None = None,
    audit: AuditTrail | None = None,
) -> FastAPI:
    """Build the app. With no arguments it reads its signing key (``aadhi_passport.keys``),
    its database (``AADHI_DATABASE_URL``) and the token key set (``AADHI_AUTH_JWKS_URL``)
    from the environment."""
    if keys is None:
        signing_key, keys = load_keys()
    passport_store = store or _default_store()
    signer = Signer(signing_key) if signing_key is not None else None
    options: dict[str, Any] = {"clock": clock} if clock is not None else {}
    audit = audit or audit_from_env()
    service = PassportService(
        passport_store, signer, keys, brand=_load_brand(), audit=audit, **options
    )

    async def signing_key_ready() -> bool:
        return service.can_sign

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        readiness_checks={"store": passport_store.ping, "signing_key": signing_key_ready},
        token_verifier=token_verifier or verifier_from_env(),
    )
    app.state.idempotency_exempt_paths = IDEMPOTENCY_EXEMPT
    app.state.passport = service
    if store is None and isinstance(passport_store, PostgresPassportStore):
        # Keep the public key history with the evidence, and read back what the file lost.
        attach_key_history(app, passport_store.database, keys)
        # Deliver stored events to the services subscribed in AADHI_EVENT_ROUTES.
        attach_relay(app, relay_from_env(SERVICE, passport_store.database, table=OUTBOX))
    app.router.on_shutdown.append(checker.close)
    for held in (passport_store, audit):
        close = getattr(held, "close", None)
        if close is not None:
            app.router.on_shutdown.append(close)
    return app


app = create_app()
