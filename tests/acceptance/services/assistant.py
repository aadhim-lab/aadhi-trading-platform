"""The AI assistant, without an outside model unless a test gives it one."""

from __future__ import annotations

import httpx
from aadhi_assistant.evidence import READS
from aadhi_assistant.main import create_app
from aadhi_assistant.pg import PostgresStore
from aadhi_assistant.providers import Provider, RulesProvider
from aadhi_assistant.settings import GatewaySettings
from aadhi_contracts import operations

from . import Kit


async def start(kit: Kit) -> None:
    p, runs = kit.platform, PostgresStore(kit.db("assistant"))

    async def seen(request: httpx.Request) -> None:
        p.assistant_requests.append(
            (request.method, request.url.host, request.headers.get("authorization", ""))
        )

    owners = sorted({o.owner for o in operations.OPERATIONS if o.operation_id in READS})
    reads = {owner: kit.client(owner, event_hooks={"request": [seen]}) for owner in owners}

    async def start_assistant(
        provider: Provider | None = None, settings: GatewaySettings | None = None
    ) -> None:
        """The assistant as it is deployed without a provider account, unless a test gives
        it a model of its own. It is handed no service token and no way to get one."""
        p.apps["assistant"] = create_app(
            store=runs, provider=provider or RulesProvider(), clients=reads,
            settings=settings or GatewaySettings(None, "No outside model is configured."),
            token_verifier=kit.verifier(),
        )  # fmt: skip

    p.restart_assistant = start_assistant
    await p.restart_assistant()
