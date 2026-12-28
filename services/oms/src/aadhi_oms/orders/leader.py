"""Which order manager may act (ADR 0068).

Two processes that both look after the same orders could send one twice, or fill it twice. So
one process at a time holds the lead, for every account. It renews the lead every few seconds.
If it stops, another process takes over once the lead has run out, with a higher epoch.

Two things keep a former leader from doing harm when it was only cut off or paused:

- every transaction names the epoch it runs under, and the database refuses a write to orders,
  fills, follow-ups or bots under any other than the current one (``migrations/0005``);
- just before an order goes to the venue, the process checks on its own clock that its lead
  still has time left (``may_send``). The clock starts before the renewal is asked for, so this
  process always thinks that its lead ends earlier than the others do.

A new leader first makes sure of what it took over (``worker.attach_worker``) and only then
takes new orders (``open``).
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable

from aadhi_sdk.db import Connection, Database
from aadhi_sdk.errors import ApiError

__all__ = ["LEAD_SECONDS", "Leadership"]

log = logging.getLogger("aadhi.oms.leader")

LEAD_SECONDS = 10.0
RENEW_SECONDS = 2.0
SEND_MARGIN_SECONDS = 3.0
"""An order is only sent with this much of the lead left: more than a venue call may take."""
TRANSACTION_IDLE_SECONDS = 15


def _own_clock() -> float:
    """Seconds that go on while the machine is suspended, where the system has such a clock.
    ``time.monotonic`` stands still then, and a paused machine would think its lead still holds."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


_LOCK = 6820016  # the name of the lock in migrations/0005


class Leadership:
    def __init__(
        self,
        database: Database,
        *,
        lead_seconds: float = LEAD_SECONDS,
        monotonic: Callable[[], float] = _own_clock,
    ) -> None:
        self._db = database
        self._lead = lead_seconds
        self._monotonic = monotonic
        self.holder = f"oms-{secrets.token_hex(8)}"
        self.epoch: int | None = None
        """The epoch this process leads under, or None while another does."""
        self._sure_until = 0.0
        self._open_for: int | None = None
        database.transaction_settings = self._settings

    def _settings(self) -> dict[str, str]:
        return {
            # -1 is never the current epoch, so a process without the lead writes nothing.
            "app.oms_epoch": str(self.epoch if self.epoch is not None else -1),
            # A process that is cut off half way through a write holds up its successor for
            # this long and no longer.
            "idle_in_transaction_session_timeout": f"{TRANSACTION_IDLE_SECONDS}s",
        }

    # Holding the lead ---------------------------------------------------------------------

    async def hold(self) -> int | None:
        """Renew the lead, or take it if it is free. Returns the epoch, None without it.

        A lead that ran out but that nobody took is renewed under the same epoch: nobody else
        acted in between."""
        asked_at = self._monotonic()
        async with self._db.no_tenant() as conn:
            epoch = await self._renew(conn) if self.epoch is not None else None
        if epoch is None:
            if self.epoch is not None:
                log.warning("another order manager took over from epoch %s", self.epoch)
                self.epoch = None
            async with self._db.no_tenant() as conn:
                epoch = await self._take(conn)
            if epoch is not None:
                log.info("leading under epoch %s", epoch)
        if epoch is not None:
            self._sure_until = asked_at + self._lead
        self.epoch = epoch
        return epoch

    async def _renew(self, conn: Connection) -> int | None:
        row = await (
            await conn.execute(
                "UPDATE execution_leader SET held_until = clock_timestamp() + make_interval(secs => %s) "
                "WHERE scope = 'orders' AND epoch = %s AND holder = %s RETURNING epoch",
                [self._lead, self.epoch, self.holder],
            )
        ).fetchone()
        return int(row["epoch"]) if row else None

    async def _take(self, conn: Connection) -> int | None:
        free = await (
            await conn.execute(
                "SELECT 1 FROM execution_leader WHERE scope = 'orders' AND held_until <= clock_timestamp()"
            )
        ).fetchone()
        if free is None:
            return None
        # Waits for writes that are under way. If one hangs, this gives up and is tried again.
        await conn.execute("SELECT set_config('lock_timeout', '2s', true)")
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", [_LOCK])
        row = await (
            await conn.execute(
                "UPDATE execution_leader SET epoch = epoch + 1, holder = %s, "
                "held_since = clock_timestamp(), "
                "held_until = clock_timestamp() + make_interval(secs => %s) "
                "WHERE scope = 'orders' AND held_until <= clock_timestamp() RETURNING epoch",
                [self.holder, self._lead],
            )
        ).fetchone()
        return int(row["epoch"]) if row else None

    async def release(self) -> None:
        """Let another process take over at once. For an orderly stop."""
        epoch, self.epoch = self.epoch, None
        if epoch is None:
            return
        async with self._db.no_tenant() as conn:
            await conn.execute(
                "UPDATE execution_leader SET held_until = clock_timestamp() "
                "WHERE scope = 'orders' AND epoch = %s AND holder = %s",
                [epoch, self.holder],
            )

    # Acting under it ----------------------------------------------------------------------

    def open(self, epoch: int) -> None:
        """What was taken over under ``epoch`` is accounted for; new orders may come."""
        self._open_for = epoch

    @property
    def active(self) -> bool:
        return self.epoch is not None and self._open_for == self.epoch

    def require(self) -> None:
        """Refuse a request that this process must not act on, before anything is stored."""
        if not self.active:
            raise ApiError.dependency_unavailable("The order manager")

    def may_send(self, epoch: int | None) -> bool:
        """Whether an order stored under ``epoch`` may still go to the venue."""
        time_left = self._sure_until - self._monotonic()
        return self.active and epoch == self.epoch and time_left >= SEND_MARGIN_SECONDS
