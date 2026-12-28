"""A program outside the platform that sends signed signals, for the tests."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from aadhi_sdk import signals
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ._platform import Workspace

STRATEGY = "vendor-trend"


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Sender:
    """It holds the private key and what a person registered for it."""

    def __init__(self, ws: Workspace, version: str) -> None:
        self.ws, self.version = ws, version
        self.key = Ed25519PrivateKey.generate()
        self.source: dict[str, Any] = {}

    @classmethod
    async def registered(cls, ws: Workspace, **limits: Any) -> Sender:
        """A source for a trend strategy of the workspace that passed its tests."""
        p = ws.platform
        templates = await p.call("listStrategyTemplates", ws.manager)
        template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
        name = f"Vendor trend {secrets.token_hex(4)}"
        version = await ws.strategy_version(template["spec"], template["kind"], name)
        p.apps["research"].state.gate_passing_runs.stand_in(ws.tenant_id, version, ws.instrument)
        sender = cls(ws, version)
        sender.source = await p.call(
            "createSignalSource", ws.manager, json=sender.registration(**limits)
        )
        return sender

    def registration(self, **changes: Any) -> dict[str, Any]:
        return {
            "name": "Vendor",
            "account_id": self.ws.account,
            "public_key": signals.public_key_text(self.key),
            "strategies": [{"strategy_ref": STRATEGY, "strategy_version_id": self.version}],
            "instrument_ids": [self.ws.instrument],
            "max_quantity": "10",
            "max_per_minute": 60,
            **changes,
        }

    def message(self, *, age: float = 0, lives: float = 600, **changes: Any) -> dict[str, Any]:
        """An unsigned message. ``age`` and ``lives`` are in seconds."""
        sent = datetime.now(UTC) - timedelta(seconds=age)
        return {
            "provider_id": self.source["source_id"],
            "external_id": f"sig-{secrets.token_hex(8)}",
            "nonce": secrets.token_hex(16),
            "key_id": self.source["keys"][0]["key_id"],
            "sent_at": stamp(sent),
            "expires_at": stamp(sent + timedelta(seconds=lives)),
            "strategy_ref": STRATEGY,
            "account_scope_ref": self.ws.account,
            "instrument_id": self.ws.instrument,
            "side": "BUY",
            "parameters": {"quantity": "2"},
            **changes,
        }

    def signed(self, **changes: Any) -> dict[str, Any]:
        return signals.sign(self.message(**changes), self.key)

    async def deliver(self, message: dict[str, Any]) -> httpx.Response:
        return await self.ws.platform.ask("ingestSignal", None, json=message)

    async def send(self, **changes: Any) -> dict[str, Any]:
        """Sign and send one, and it must get a receipt."""
        answer = await self.deliver(self.signed(**changes))
        assert answer.status_code == 202, answer.text
        receipt: dict[str, Any] = answer.json()
        assert receipt["simulated"] is True
        return receipt
