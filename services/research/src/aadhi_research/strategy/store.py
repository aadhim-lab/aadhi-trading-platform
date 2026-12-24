"""Where strategies, their versions and backtests are kept.

``InMemoryResearchStore`` serves tests and local development. ``pgstore.PostgresResearchStore``
is the permanent store and follows ``migrations/0003_strategy_backtest.sql``. Every method
takes the tenant from the verified caller; nothing is ever looked up without it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Protocol

from aadhi_contracts import models
from aadhi_sdk.errors import ApiError

__all__ = ["IdempotencyMismatch", "InMemoryResearchStore", "ResearchStore", "UnavailableResearchStore"]  # fmt: skip


class IdempotencyMismatch(Exception):
    """An idempotency key was reused with a different request."""


class ResearchStore(Protocol):
    async def ping(self) -> bool: ...

    async def seen(self, tenant_id: str, key: str, request_hash: str) -> str | None:
        """ID of the record a key created earlier, or None. Raises on a different request."""
        ...

    async def remember(self, tenant_id: str, key: str, request_hash: str, record_id: str) -> None: ...  # fmt: skip

    async def put_strategy(self, strategy: models.Strategy) -> None: ...

    async def get_strategy(self, tenant_id: str, strategy_id: str) -> models.Strategy | None: ...

    async def list_strategies(self, tenant_id: str) -> list[models.Strategy]: ...

    async def change_strategy(
        self, tenant_id: str, strategy_id: str, change: Callable[[models.Strategy], models.Strategy]
    ) -> models.Strategy | None:
        """Apply ``change`` to the stored strategy atomically and return the new state."""
        ...

    async def find_version(
        self, tenant_id: str, strategy_version_id: str
    ) -> tuple[models.Strategy, models.StrategyVersion] | None: ...

    async def put_backtest(
        self,
        tenant_id: str,
        backtest: models.Backtest,
        curve: dict[str, Any] | None = None,
        event: models.EventEnvelope | None = None,
    ) -> None:
        """Store the backtest, with its curve and the event that announces it when given,
        all or nothing."""
        ...

    async def get_backtest(self, tenant_id: str, backtest_id: str) -> models.Backtest | None: ...

    async def get_curve(self, tenant_id: str, backtest_id: str) -> dict[str, Any] | None: ...

    async def list_backtests(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.Backtest]:
        """Newest first."""
        ...

    async def put_evaluation(self, tenant_id: str, evaluation: models.ExperimentResult) -> None: ...

    async def get_evaluation(
        self, tenant_id: str, evaluation_id: str
    ) -> models.ExperimentResult | None: ...

    async def list_evaluations(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.ExperimentResult]:
        """Newest first."""
        ...

    async def add_event(self, envelope: models.EventEnvelope) -> None: ...


class UnavailableResearchStore:
    """Stands in when a deployed service has no database. It is never ready and refuses
    every call, so nothing is kept in memory that the next restart would lose."""

    async def ping(self) -> bool:
        return False

    async def close(self) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        async def refuse(*_: Any, **__: Any) -> Any:
            raise ApiError.dependency_unavailable("The database")

        return refuse


class InMemoryResearchStore:
    """Keeps everything in the process. For tests and local development only."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: dict[tuple[str, str], tuple[str, str]] = {}
        self._strategies: dict[tuple[str, str], models.Strategy] = {}
        self._backtests: dict[tuple[str, str], models.Backtest] = {}
        self._curves: dict[tuple[str, str], dict[str, Any]] = {}
        self._evaluations: dict[tuple[str, str], models.ExperimentResult] = {}
        self._outbox: list[models.EventEnvelope] = []

    async def ping(self) -> bool:
        return True

    async def seen(self, tenant_id: str, key: str, request_hash: str) -> str | None:
        found = self._keys.get((tenant_id, key))
        if found is None:
            return None
        if found[0] != request_hash:
            raise IdempotencyMismatch
        return found[1]

    async def remember(self, tenant_id: str, key: str, request_hash: str, record_id: str) -> None:
        with self._lock:
            self._keys.setdefault((tenant_id, key), (request_hash, record_id))

    async def put_strategy(self, strategy: models.Strategy) -> None:
        with self._lock:
            self._strategies[(strategy.tenant_id, strategy.strategy_id)] = strategy.model_copy(deep=True)  # fmt: skip

    async def get_strategy(self, tenant_id: str, strategy_id: str) -> models.Strategy | None:
        found = self._strategies.get((tenant_id, strategy_id))
        return found.model_copy(deep=True) if found is not None else None

    async def list_strategies(self, tenant_id: str) -> list[models.Strategy]:
        return sorted(
            (s.model_copy(deep=True) for (tenant, _), s in self._strategies.items() if tenant == tenant_id),
            key=lambda s: s.strategy_id,
        )  # fmt: skip

    async def change_strategy(
        self, tenant_id: str, strategy_id: str, change: Callable[[models.Strategy], models.Strategy]
    ) -> models.Strategy | None:
        with self._lock:
            found = self._strategies.get((tenant_id, strategy_id))
            if found is None:
                return None
            changed = change(found.model_copy(deep=True))
            self._strategies[(tenant_id, strategy_id)] = changed
            return changed.model_copy(deep=True)

    async def find_version(
        self, tenant_id: str, strategy_version_id: str
    ) -> tuple[models.Strategy, models.StrategyVersion] | None:
        for (tenant, _), strategy in self._strategies.items():
            if tenant != tenant_id:
                continue
            for version in strategy.versions:
                if version.strategy_version_id == strategy_version_id:
                    return strategy.model_copy(deep=True), version.model_copy(deep=True)
        return None

    async def put_backtest(
        self,
        tenant_id: str,
        backtest: models.Backtest,
        curve: dict[str, Any] | None = None,
        event: models.EventEnvelope | None = None,
    ) -> None:
        with self._lock:
            self._backtests[(tenant_id, backtest.backtest_id)] = backtest.model_copy(deep=True)
            if curve is not None:
                self._curves[(tenant_id, backtest.backtest_id)] = curve
            if event is not None:
                self._outbox.append(event)

    async def get_backtest(self, tenant_id: str, backtest_id: str) -> models.Backtest | None:
        found = self._backtests.get((tenant_id, backtest_id))
        return found.model_copy(deep=True) if found is not None else None

    async def get_curve(self, tenant_id: str, backtest_id: str) -> dict[str, Any] | None:
        return self._curves.get((tenant_id, backtest_id))

    async def list_backtests(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.Backtest]:
        found = [
            b.model_copy(deep=True)
            for (tenant, _), b in self._backtests.items()
            if tenant == tenant_id and (strategy_id is None or b.strategy_id == strategy_id)
        ]
        return sorted(found, key=lambda b: b.backtest_id, reverse=True)

    async def put_evaluation(self, tenant_id: str, evaluation: models.ExperimentResult) -> None:
        with self._lock:
            self._evaluations[(tenant_id, evaluation.evaluation_id)] = evaluation.model_copy(deep=True)  # fmt: skip

    async def get_evaluation(
        self, tenant_id: str, evaluation_id: str
    ) -> models.ExperimentResult | None:
        found = self._evaluations.get((tenant_id, evaluation_id))
        return found.model_copy(deep=True) if found is not None else None

    async def list_evaluations(
        self, tenant_id: str, strategy_id: str | None = None
    ) -> list[models.ExperimentResult]:
        found = [
            e.model_copy(deep=True)
            for (tenant, _), e in self._evaluations.items()
            if tenant == tenant_id and (strategy_id is None or e.strategy_id == strategy_id)
        ]
        return sorted(found, key=lambda e: e.evaluation_id, reverse=True)

    async def add_event(self, envelope: models.EventEnvelope) -> None:
        with self._lock:
            self._outbox.append(envelope)

    async def outbox(self) -> list[models.EventEnvelope]:
        """Events written so far, for tests."""
        return list(self._outbox)
