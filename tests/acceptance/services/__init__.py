"""How each service is started for the acceptance tests, one file per service.

``running`` in ``_platform.py`` starts every file in this folder, so a new service adds a
file and edits none. The file is named as the service. Its ``start`` builds the real
application over ``Kit``'s database, clients and tokens; an optional ``begin`` runs once
every application is there.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import secrets
from collections.abc import Awaitable, Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any

import httpx
from aadhi_sdk import testing
from aadhi_sdk.db import Database
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay, OutboxTable
from aadhi_sdk.tokens import JwksUrlKeySource, JwtTokenVerifier, ServiceTokenClient

if TYPE_CHECKING:
    from .._platform import Platform

NAMES = tuple(sorted(module.name for module in pkgutil.iter_modules(__path__)))


class Kit:
    """What a service is started with. Everything made here is closed by ``close``."""

    def __init__(
        self,
        platform: Platform,
        database: testing.TestDatabase,
        routes: dict[str, list[str]],
        route: Callable[[str | None], httpx.AsyncBaseTransport],
    ) -> None:
        self.platform, self.database, self.routes = platform, database, routes
        self.route = route
        """The network: to one service, or to the one the request names."""
        self.issuer = ""
        """Who signs the tokens; set by the control service."""
        self.intakes = httpx.AsyncClient(
            transport=route(None), event_hooks={"request": [self._seen]}
        )
        self._relays: list[tuple[int, str, OutboxRelay]] = []
        self._closing: list[Callable[[], Awaitable[None]]] = [self.intakes.aclose]

    async def _seen(self, request: httpx.Request) -> None:
        token = request.headers["authorization"].removeprefix("Bearer ")
        received = self.platform.deliveries.setdefault(request.url.host, [])
        received.append((token, json.loads(request.content)))

    def verifier(self) -> JwtTokenVerifier:
        source = JwksUrlKeySource("http://control/v1/auth/jwks", transport=self.route("control"))
        return JwtTokenVerifier(source, issuer=self.issuer)

    def client(self, service: str, **options: Any) -> httpx.AsyncClient:
        made = httpx.AsyncClient(
            transport=self.route(service), base_url=f"http://{service}", **options
        )
        self._closing.append(made.aclose)
        return made

    def tokens(self, service: str) -> ServiceTokenClient:
        return ServiceTokenClient(
            "http://control", service=service, secret=self.platform.service_secrets[service],
            transport=self.route("control"),
        )  # fmt: skip

    def db(self, service: str) -> Database:
        return self.closes(
            Database(self.database.service_dsn(service), service=service, max_size=4)
        )

    def closes[T: Any](self, store: T) -> T:
        """``store`` is closed when the test ends."""
        self._closing.append(store.close)
        return store

    def relay(self, service: str, store: Database, table: OutboxTable, *, place: int) -> None:
        """Deliver the service's events. ``deliver`` runs the relays by ``place``, so that
        what one service makes of another's event can go out in the same pass."""
        delivery = HttpDelivery(self.routes, self.tokens(service).token_for, self.intakes)
        made = OutboxRelay(store, delivery, table=table, topics=delivery.topics)
        self.add_relay(service, made, place=place)

    def add_relay(self, service: str, relay: OutboxRelay, *, place: int) -> None:
        self._relays.append((place, service, relay))

    def relays(self) -> dict[str, OutboxRelay]:
        ordered = sorted(self._relays, key=lambda entry: entry[:2])
        return {service: relay for _, service, relay in ordered}

    async def start(self) -> None:
        """Control first, because the others check tokens against its keys."""
        for name in sorted(NAMES, key=lambda name: (name != "control", name)):
            await _module(name).start(self)
        for name in NAMES:
            begin = getattr(_module(name), "begin", None)
            if begin is not None:
                await begin(self)

    async def close(self) -> None:
        for close in self._closing:
            await close()


def _module(name: str) -> ModuleType:
    return importlib.import_module(f"{__name__}.{name}")


def new_secrets() -> dict[str, str]:
    """A secret of its own for every service."""
    return {name: secrets.token_urlsafe(32) for name in NAMES}
