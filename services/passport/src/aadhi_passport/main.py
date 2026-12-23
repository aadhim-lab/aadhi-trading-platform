"""Entry point of the passport service: ``uvicorn aadhi_passport.main:app``."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from aadhi_sdk.auth import TokenVerifier
from aadhi_sdk.service import create_service
from fastapi import FastAPI

from aadhi_passport import __version__
from aadhi_passport.api import IDEMPOTENCY_EXEMPT, build_router
from aadhi_passport.keys import KeyRing, SigningKey, load_keys
from aadhi_passport.service import PassportService
from aadhi_passport.signer import Signer
from aadhi_passport.store import InMemoryPassportStore, PassportStore

SERVICE = "passport"
BRAND_FILE_ENV = "AADHI_BRAND_FILE"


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
) -> FastAPI:
    """Build the app. With no arguments it reads its key from the environment
    (``aadhi_passport.keys``) and keeps events in memory, which suits development only."""
    if keys is None:
        signing_key, keys = load_keys()
    passport_store = store or InMemoryPassportStore()
    signer = Signer(signing_key) if signing_key is not None else None
    options: dict[str, Any] = {"clock": clock} if clock is not None else {}
    service = PassportService(passport_store, signer, keys, brand=_load_brand(), **options)

    async def signing_key_ready() -> bool:
        return service.can_sign

    app = create_service(
        SERVICE,
        version=__version__,
        routers=[build_router(service)],
        readiness_checks={"store": passport_store.ping, "signing_key": signing_key_ready},
        token_verifier=token_verifier,
    )
    app.state.idempotency_exempt_paths = IDEMPOTENCY_EXEMPT
    app.state.passport = service
    return app


app = create_app()
