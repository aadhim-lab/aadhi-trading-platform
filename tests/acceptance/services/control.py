"""The control service: people, sessions, tokens, the audit trail and alerts."""

from __future__ import annotations

import hashlib
import secrets

from aadhi_control.main import create_app, outbox_relay
from aadhi_control.settings import Settings
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import Kit


async def start(kit: Kit) -> None:
    p = kit.platform
    hashes = {n: hashlib.sha256(s.encode()).hexdigest() for n, s in p.service_secrets.items()}
    settings = Settings(
        signing_key=Ed25519PrivateKey.generate(), data_key=secrets.token_bytes(32),
        environment="test", database_url=kit.database.service_dsn("control"),
        service_secret_hashes=hashes, password_time_cost=1, password_memory_kib=64,
        # A mailbox, so that the choices are open. Nothing starts the loop that would use it.
        smtp_host="smtp.example.com", smtp_username="alerts@example.com",
        smtp_from="alerts@example.com", smtp_password=secrets.token_hex(8),
    )  # fmt: skip
    kit.issuer = settings.issuer
    app = p.apps["control"] = create_app(settings)
    if app.state.control.database is not None:
        kit.closes(app.state.control.database)


async def begin(kit: Kit) -> None:
    relay = outbox_relay(kit.platform.apps["control"].state.control, client=kit.intakes)
    assert relay is not None
    kit.add_relay("control", relay, place=10)
