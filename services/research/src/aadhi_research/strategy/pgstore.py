"""The permanent store of strategies and backtests: PostgreSQL, following
``migrations/0003_strategy_backtest.sql``.

Every statement runs in a transaction scoped to the caller's tenant (``aadhi_sdk.db``), so
row-level security covers every read and write. A finished backtest and the event that
announces it are written in one transaction.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from aadhi_contracts import models
from aadhi_sdk.db import Database
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from aadhi_research.strategy.store import IdempotencyMismatch

__all__ = ["PostgresResearchStore"]


def _text(model: Any) -> str:
    data = model.model_dump(mode="json", by_alias=True) if hasattr(model, "model_dump") else model
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _curve_text(curve: dict[str, Any]) -> str:
    return _text(
        {
            "segment": curve["segment"],
            "points": [point.model_dump(mode="json", by_alias=True) for point in curve["points"]],
            "fills": [fill.model_dump(mode="json", by_alias=True) for fill in curve["fills"]],
            "trades": [t.model_dump(mode="json", by_alias=True) for t in curve.get("trades", [])],
        }
    )


class PostgresResearchStore:
    def __init__(self, database: Database) -> None:
        self._db = database

    @property
    def database(self) -> Database:
        return self._db

    async def close(self) -> None:
        await self._db.close()

    async def ping(self) -> bool:
        try:
            return await self._db.ping()
        except Exception:
            return False

    # -- idempotency ----------------------------------------------------------------------

    async def seen(self, tenant_id: str, key: str, request_hash: str) -> str | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT request_hash, record_id FROM research_requests "
                    "WHERE tenant_id = %s AND idempotency_key = %s",
                    [tenant_id, key],
                )
            ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyMismatch
        return str(row["record_id"])

    async def remember(self, tenant_id: str, key: str, request_hash: str, record_id: str) -> None:
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO research_requests (tenant_id, idempotency_key, request_hash, record_id) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [tenant_id, key, request_hash, record_id],
            )

    # -- strategies -----------------------------------------------------------------------

    @staticmethod
    async def _write_strategy(conn: AsyncConnection[Any], strategy: models.Strategy) -> None:
        await conn.execute(
            "INSERT INTO strategies (tenant_id, strategy_id, record) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, strategy_id) "
            "DO UPDATE SET record = EXCLUDED.record, updated_at = now()",
            [strategy.tenant_id, strategy.strategy_id, _text(strategy)],
        )
        for version in strategy.versions:
            await conn.execute(
                "INSERT INTO strategy_versions (tenant_id, strategy_version_id, strategy_id) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                [strategy.tenant_id, version.strategy_version_id, strategy.strategy_id],
            )

    async def put_strategy(self, strategy: models.Strategy) -> None:
        async with self._db.tenant(strategy.tenant_id) as conn:
            await self._write_strategy(conn, strategy)

    async def get_strategy(self, tenant_id: str, strategy_id: str) -> models.Strategy | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM strategies WHERE tenant_id = %s AND strategy_id = %s",
                    [tenant_id, strategy_id],
                )
            ).fetchone()
        return models.Strategy.model_validate_json(row["record"]) if row is not None else None

    async def list_strategies(self, tenant_id: str) -> list[models.Strategy]:
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(
                    "SELECT record FROM strategies WHERE tenant_id = %s ORDER BY strategy_id",
                    [tenant_id],
                )
            ).fetchall()
        return [models.Strategy.model_validate_json(row["record"]) for row in rows]

    async def change_strategy(
        self, tenant_id: str, strategy_id: str, change: Callable[[models.Strategy], models.Strategy]
    ) -> models.Strategy | None:
        async with self._db.tenant(tenant_id) as conn:
            # The row lock makes two changes to one strategy happen one after the other.
            row = await (
                await conn.execute(
                    "SELECT record FROM strategies WHERE tenant_id = %s AND strategy_id = %s "
                    "FOR UPDATE",
                    [tenant_id, strategy_id],
                )
            ).fetchone()
            if row is None:
                return None
            changed = change(models.Strategy.model_validate_json(row["record"]))
            if changed.tenant_id != tenant_id or changed.strategy_id != strategy_id:
                raise ValueError("a change may not move a strategy")
            await self._write_strategy(conn, changed)
        return changed.model_copy(deep=True)

    async def find_version(
        self, tenant_id: str, strategy_version_id: str
    ) -> tuple[models.Strategy, models.StrategyVersion] | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT s.record FROM strategy_versions v JOIN strategies s "
                    "ON s.tenant_id = v.tenant_id AND s.strategy_id = v.strategy_id "
                    "WHERE v.tenant_id = %s AND v.strategy_version_id = %s",
                    [tenant_id, strategy_version_id],
                )
            ).fetchone()
        if row is None:
            return None
        strategy = models.Strategy.model_validate_json(row["record"])
        for version in strategy.versions:
            if version.strategy_version_id == strategy_version_id:
                return strategy, version
        return None

    # -- backtests ------------------------------------------------------------------------

    async def put_backtest(
        self,
        tenant_id: str,
        backtest: models.Backtest,
        curve: dict[str, Any] | None = None,
        event: models.EventEnvelope | None = None,
    ) -> None:
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO backtests (tenant_id, backtest_id, strategy_id, status, record, curve) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, backtest_id) DO UPDATE "
                "SET status = EXCLUDED.status, record = EXCLUDED.record, updated_at = now(), "
                "curve = COALESCE(EXCLUDED.curve, backtests.curve)",
                [
                    tenant_id,
                    backtest.backtest_id,
                    backtest.strategy_id,
                    backtest.status.value,
                    _text(backtest),
                    _curve_text(curve) if curve is not None else None,
                ],
            )
            if event is not None:
                await self._write_event(conn, tenant_id, event)

    async def get_backtest(self, tenant_id: str, backtest_id: str) -> models.Backtest | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM backtests WHERE tenant_id = %s AND backtest_id = %s",
                    [tenant_id, backtest_id],
                )
            ).fetchone()
        return models.Backtest.model_validate_json(row["record"]) if row is not None else None

    async def get_curve(self, tenant_id: str, backtest_id: str) -> dict[str, Any] | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT curve FROM backtests WHERE tenant_id = %s AND backtest_id = %s",
                    [tenant_id, backtest_id],
                )
            ).fetchone()
        if row is None or row["curve"] is None:
            return None
        stored = json.loads(row["curve"])
        return {
            "segment": stored["segment"],
            "points": [models.EquityPoint.model_validate(point) for point in stored["points"]],
            "fills": [models.BacktestFill.model_validate(fill) for fill in stored["fills"]],
            "trades": [models.BacktestTrade.model_validate(t) for t in stored.get("trades", [])],
        }

    async def list_backtests(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.Backtest]:
        query = "SELECT record FROM backtests WHERE tenant_id = %s"
        values = [tenant_id]
        if strategy_id is not None:
            query += " AND strategy_id = %s"
            values.append(strategy_id)
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(query + " ORDER BY backtest_id DESC", values)
            ).fetchall()
        return [models.Backtest.model_validate_json(row["record"]) for row in rows]

    # -- evaluations ----------------------------------------------------------------------

    async def put_evaluation(self, tenant_id: str, evaluation: models.ExperimentResult) -> None:
        async with self._db.tenant(tenant_id) as conn:
            await conn.execute(
                "INSERT INTO evaluations (tenant_id, evaluation_id, strategy_id, status, record) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, evaluation_id) DO UPDATE "
                "SET status = EXCLUDED.status, record = EXCLUDED.record, updated_at = now()",
                [
                    tenant_id,
                    evaluation.evaluation_id,
                    evaluation.strategy_id,
                    evaluation.status.value,
                    _text(evaluation),
                ],
            )

    async def get_evaluation(
        self, tenant_id: str, evaluation_id: str
    ) -> models.ExperimentResult | None:
        async with self._db.tenant(tenant_id) as conn:
            row = await (
                await conn.execute(
                    "SELECT record FROM evaluations WHERE tenant_id = %s AND evaluation_id = %s",
                    [tenant_id, evaluation_id],
                )
            ).fetchone()
        if row is None:
            return None
        return models.ExperimentResult.model_validate_json(row["record"])

    async def list_evaluations(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.ExperimentResult]:
        query = "SELECT record FROM evaluations WHERE tenant_id = %s"
        values = [tenant_id]
        if strategy_id is not None:
            query += " AND strategy_id = %s"
            values.append(strategy_id)
        async with self._db.tenant(tenant_id) as conn:
            rows = await (
                await conn.execute(query + " ORDER BY evaluation_id DESC", values)
            ).fetchall()
        return [models.ExperimentResult.model_validate_json(row["record"]) for row in rows]

    # -- events ---------------------------------------------------------------------------

    @staticmethod
    async def _write_event(
        conn: AsyncConnection[Any], tenant_id: str, envelope: models.EventEnvelope
    ) -> None:
        data = envelope.model_dump(mode="json", by_alias=True)
        await conn.execute(
            "INSERT INTO outbox (event_id, tenant_id, topic, envelope) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (event_id) DO NOTHING",
            [data["event_id"], tenant_id, data["event_type"], Jsonb(data)],
        )

    async def add_event(self, envelope: models.EventEnvelope) -> None:
        tenant_id = envelope.tenant_id
        if not tenant_id:
            raise ValueError("an event of this service always belongs to a tenant")
        async with self._db.tenant(tenant_id) as conn:
            await self._write_event(conn, tenant_id, envelope)
