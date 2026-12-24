"""The research service: strategies, backtests, VORO and its calibrations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from aadhi_contracts import models
from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.main import create_app
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.voro.calibration import CalibrationService, PostgresCalibrationStore
from aadhi_research.voro.context_api import HttpEventFeed
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import HttpMarketPort, HttpPassportPort
from aadhi_research.voro.service import VoroService
from aadhi_sdk.ids import new_id

from . import Kit


class GatePassingRuns:
    """Where VORO reads a strategy version's tested trades.

    No strategy passes the research gate honestly on the generated prices of this
    platform, so for the strategy versions named with ``stand_in`` a gate-passing run is
    stood in. Everything else is read from the real backtest service. How a forecast
    follows from stored trades is proved in ``services/research/tests/test_voro_signals.py``.
    """

    def __init__(self) -> None:
        self.real: Any = None
        self._stood_in: dict[tuple[str, str], models.BacktestTrades] = {}

    def stand_in(self, tenant_id: str, strategy_version_id: str, instrument_id: str) -> None:
        start = datetime(2025, 1, 2, tzinfo=UTC)
        trades = [
            {
                "instrument_id": instrument_id, "side": "BUY",
                "entry_time": (start + timedelta(days=n)).isoformat(),
                "exit_time": (start + timedelta(days=n, hours=4)).isoformat(),
                "entry_price": "100", "exit_price": "104" if n % 8 else "99", "quantity": "1",
                "gross_return": "0.04" if n % 8 else "-0.01",
                "net_return": "0.037" if n % 8 else "-0.013", "fold": 1 + n // 10, "sample": "OUT",
            }
            for n in range(40)
        ]  # fmt: skip
        self._stood_in[(tenant_id, strategy_version_id)] = models.BacktestTrades.model_validate(
            {
                "backtest_id": new_id("backtest"), "strategy_version_id": strategy_version_id,
                "currency": "INR", "interval": "1h", "dataset_hash": "0" * 64,
                "gate_version": "stand-in", "verdict": "PASSES_RESEARCH_GATE",
                "trades": trades, "simulated": True,
            }
        )  # fmt: skip

    async def trade_evidence(
        self, tenant_id: str, strategy_version_id: str
    ) -> models.BacktestTrades | None:
        stood_in = self._stood_in.get((tenant_id, strategy_version_id))
        if stood_in is not None:
            return stood_in
        found: models.BacktestTrades | None = await self.real.trade_evidence(
            tenant_id, strategy_version_id
        )
        return found


async def start(kit: Kit) -> None:
    p, database, token = kit.platform, kit.db("research"), kit.tokens("research").token_for
    market = HttpMarketPort(kit.client("data"), token)
    runs = GatePassingRuns()
    p.apps["research"] = create_app(
        trade_evidence=runs,
        voro=VoroService(
            PostgresCandidateStore(database), HttpPassportPort(kit.client("passport"), token),
            market=market, clock=p.market_clock,
        ),
        calibrations=CalibrationService(
            PostgresCalibrationStore(database), market, clock=p.market_clock
        ),
        store=PostgresResearchStore(database),
        market=HttpMarketData("http://data", transport=kit.route("data")),
        events=HttpEventFeed("http://data", transport=kit.route("data")),
        token_verifier=kit.verifier(),
    )  # fmt: skip
    runs.real = p.apps["research"].state.backtests
    p.apps["research"].state.gate_passing_runs = runs
