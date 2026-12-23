"""Publishing a service's outbox to the services that consume its events (ADR 0007).

A service writes each event to its ``outbox`` table in the same transaction as the change
the event describes. ``OutboxRelay`` reads what is not yet published, hands it to a
``Publisher`` and marks it published.

Guarantees:

- **At least once.** A row is marked only after the publisher accepted it. If the mark is
  lost the event is sent again; consumers drop repeats by ``event_id``.
- **In order per partition key.** Rows are sent in the order they were written. When one
  fails, later rows with the same ``partition_key`` wait for it; other keys go on.
- **One relay at a time per row.** Rows are locked while they are sent, so several
  relays can run side by side.

For the beta the bus is direct delivery: ``HttpDelivery`` posts each event to the intake
endpoint of every service subscribed to its topic, with the sending service's own token for
the event's tenant. Routes come from ``AADHI_EVENT_ROUTES``, a JSON object of topic to
intake URLs. A relay sends only the topics it has a route for; the rest stay in the outbox.
A broker can replace ``HttpDelivery`` behind the same ``Publisher`` interface.

Wiring a service (see ``relay_from_env`` and ``attach_relay``)::

    relay = relay_from_env("ingress", database, table=OutboxTable(order_by="seq"))
    attach_relay(app, relay)

The outbox is tenant data under row-level security, and the relay has no tenant. Reading it
therefore needs the two policies and the trigger in ``RELAY_ACCESS_SQL``, which a service
adds in a migration: with the transaction setting ``app.outbox_relay`` on, a transaction
may read outbox rows of every tenant and set ``published_at``, and nothing else. The relay
is the only code that turns the setting on.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

import httpx
from fastapi import FastAPI

from aadhi_sdk.db import Database
from aadhi_sdk.tokens import ServiceTokenClient

__all__ = [
    "RELAY_ACCESS_SQL",
    "ROUTES_ENV",
    "HttpDelivery",
    "OutboxRelay",
    "OutboxTable",
    "Publisher",
    "RelayResult",
    "attach_relay",
    "relay_from_env",
    "routes_from_env",
]

ROUTES_ENV: Final = "AADHI_EVENT_ROUTES"

log = logging.getLogger("aadhi.outbox")

RELAY_ACCESS_SQL: Final = """
DROP POLICY IF EXISTS outbox_relay_read ON outbox;
CREATE POLICY outbox_relay_read ON outbox FOR SELECT
  USING (current_setting('app.outbox_relay', true) = 'on');
DROP POLICY IF EXISTS outbox_relay_mark ON outbox;
CREATE POLICY outbox_relay_mark ON outbox FOR UPDATE
  USING (current_setting('app.outbox_relay', true) = 'on')
  WITH CHECK (current_setting('app.outbox_relay', true) = 'on');

CREATE OR REPLACE FUNCTION outbox_only_mark_published() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.published_at IS NOT NULL
     OR NEW.published_at IS NULL
     OR (to_jsonb(NEW) - 'published_at') IS DISTINCT FROM (to_jsonb(OLD) - 'published_at') THEN
    RAISE EXCEPTION 'an outbox row changes once, and only to be marked published';
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS outbox_only_mark_published ON outbox;
CREATE TRIGGER outbox_only_mark_published
  BEFORE UPDATE ON outbox FOR EACH ROW EXECUTE FUNCTION outbox_only_mark_published();
"""
"""What a service's migration adds so that its outbox can be relayed. Copy it into the
migration file as it is (migrations are plain SQL and are never generated)."""

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


class Publisher(Protocol):
    async def publish(
        self, *, topic: str, key: str, value: bytes, event_id: str, tenant_id: str | None
    ) -> None:
        """Hand one event to the bus. Returns only when the bus has accepted it."""
        ...


@dataclass(frozen=True, slots=True)
class OutboxTable:
    """Where a service keeps its outbox. The defaults fit the platform's usual shape."""

    id_column: str = "event_id"
    order_by: str = "position"
    """Column that gives the order in which rows were written."""

    def __post_init__(self) -> None:
        for name in (self.id_column, self.order_by):
            if not _IDENTIFIER.match(name):
                raise ValueError(f"{name!r} is not a column name")


@dataclass(frozen=True, slots=True)
class RelayResult:
    published: int
    failed: int
    """Events the publisher refused in this pass. They stay in the outbox."""
    waiting: int
    """Events held back because an earlier event with the same key failed."""


class OutboxRelay:
    def __init__(
        self,
        database: Database,
        publisher: Publisher,
        *,
        table: OutboxTable | None = None,
        batch_size: int = 100,
        topics: Sequence[str] | None = None,
    ) -> None:
        """``topics`` limits the relay to those event types; ``None`` sends everything."""
        if not 1 <= batch_size <= 1000:
            raise ValueError("batch_size must be between 1 and 1000")
        self._topics = None if topics is None else sorted(set(topics))
        self._db = database
        self._publisher = publisher
        self._table = table or OutboxTable()
        self._batch = batch_size

    async def run_once(self) -> RelayResult:
        """Send one batch of unpublished events."""
        table = self._table
        published = failed = waiting = 0
        blocked: set[tuple[str, str]] = set()
        async with self._db.no_tenant() as conn:
            await conn.execute("SELECT set_config('app.outbox_relay', 'on', true)")
            rows = await (
                await conn.execute(
                    # Column names are checked identifiers, never request data.
                    f"SELECT {table.id_column} AS id, envelope::text AS envelope FROM outbox "  # noqa: S608
                    "WHERE published_at IS NULL "
                    "AND (%s::text[] IS NULL OR envelope::jsonb->>'event_type' = ANY(%s)) "
                    f"ORDER BY {table.order_by} LIMIT %s FOR UPDATE SKIP LOCKED",
                    [self._topics, self._topics, self._batch],
                )
            ).fetchall()
            for row in rows:
                envelope: dict[str, Any] = json.loads(row["envelope"])
                topic = str(envelope["event_type"])
                key = str(envelope["partition_key"])
                if (topic, key) in blocked:
                    waiting += 1
                    continue
                try:
                    await self._publisher.publish(
                        topic=topic,
                        key=key,
                        value=row["envelope"].encode("utf-8"),
                        event_id=str(envelope["event_id"]),
                        tenant_id=envelope.get("tenant_id"),
                    )
                except Exception:
                    log.warning(
                        "event not published; it stays in the outbox",
                        extra={"fields": {"topic": topic, "event_id": envelope["event_id"]}},
                        exc_info=True,
                    )
                    blocked.add((topic, key))
                    failed += 1
                    continue
                await conn.execute(
                    f"UPDATE outbox SET published_at = now() WHERE {table.id_column} = %s",  # noqa: S608
                    [row["id"]],
                )
                published += 1
        return RelayResult(published, failed, waiting)

    async def drain(self, *, max_batches: int = 1000) -> RelayResult:
        """Send batches until nothing is left or a pass makes no progress."""
        published = failed = waiting = 0
        for _ in range(max_batches):
            result = await self.run_once()
            published += result.published
            failed, waiting = result.failed, result.waiting
            if result.published == 0 or result.published < self._batch:
                break
        return RelayResult(published, failed, waiting)

    async def run_forever(self, *, idle_seconds: float = 0.5, error_seconds: float = 5.0) -> None:
        """Relay until cancelled. A failing pass is logged and tried again; it never stops
        the relay and never loses an event."""
        while True:
            try:
                result = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox relay pass failed")
                await asyncio.sleep(error_seconds)
                continue
            if result.failed:
                await asyncio.sleep(error_seconds)
            elif result.published < self._batch:
                await asyncio.sleep(idle_seconds)


class HttpDelivery:
    """Delivers each event to the intake endpoint of every subscriber of its topic.

    The body is ``{"events": [envelope]}``. The call carries the sending service's own
    token for the event's tenant, so the receiver takes the tenant from a verified token like
    everywhere else. An intake must be idempotent by ``event_id``: an event is sent again
    whenever any subscriber did not confirm it.
    """

    def __init__(
        self,
        routes: Mapping[str, Sequence[str]],
        token_for_tenant: Callable[[str], Awaitable[str]],
        client: httpx.AsyncClient,
    ) -> None:
        self._routes = {topic: tuple(urls) for topic, urls in routes.items() if urls}
        self._token_for_tenant = token_for_tenant
        self._client = client

    @property
    def topics(self) -> list[str]:
        return sorted(self._routes)

    async def publish(
        self, *, topic: str, key: str, value: bytes, event_id: str, tenant_id: str | None
    ) -> None:
        urls = self._routes.get(topic)
        if not urls:
            raise LookupError(f"no subscriber is configured for {topic}")
        if not tenant_id:
            raise ValueError("an event without a tenant cannot be delivered to a tenant intake")
        token = await self._token_for_tenant(tenant_id)
        body = b'{"events":[' + value + b"]}"
        for url in urls:
            response = await self._client.post(
                url,
                content=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": f"event-{event_id}",
                },
            )
            if not 200 <= response.status_code < 300:
                raise RuntimeError(f"{url} answered {response.status_code} for {event_id}")

    async def close(self) -> None:
        await self._client.aclose()


def routes_from_env() -> dict[str, list[str]]:
    """Topic to intake URLs, from ``AADHI_EVENT_ROUTES``. Empty when it is not set. A value
    that is not a JSON object of lists of http(s) URLs is a configuration error."""
    raw = os.environ.get(ROUTES_ENV, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"{ROUTES_ENV} is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{ROUTES_ENV} must be an object of topic to URLs")
    routes: dict[str, list[str]] = {}
    for topic, urls in parsed.items():
        if not isinstance(urls, list) or not all(
            isinstance(url, str) and url.startswith(("http://", "https://")) for url in urls
        ):
            raise RuntimeError(f"{ROUTES_ENV}: {topic} must list http(s) URLs")
        routes[str(topic)] = list(urls)
    return routes


def relay_from_env(
    service: str,
    database: Database | None,
    *,
    table: OutboxTable | None = None,
    timeout_seconds: float = 5.0,
) -> OutboxRelay | None:
    """The relay for ``service``, or None when it has no database, no routes or no service
    credentials (``AADHI_CONTROL_URL``, ``AADHI_SERVICE_SECRET``). With None, events simply
    stay in the outbox until a relay is configured; nothing is lost."""
    routes = routes_from_env()
    tokens = ServiceTokenClient.from_env(service)
    if database is None or not routes or tokens is None:
        return None
    delivery = HttpDelivery(routes, tokens.token_for, httpx.AsyncClient(timeout=timeout_seconds))
    return OutboxRelay(database, delivery, table=table, topics=delivery.topics)


def attach_relay(app: FastAPI, relay: OutboxRelay | None) -> None:
    """Run ``relay`` for as long as the app runs. Does nothing for None."""
    if relay is None:
        return
    tasks: list[asyncio.Task[None]] = []

    async def start() -> None:
        tasks.append(asyncio.create_task(relay.run_forever()))

    async def stop() -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        close = getattr(relay._publisher, "close", None)
        if close is not None:
            await close()

    app.router.on_startup.append(start)
    app.router.on_shutdown.append(stop)
