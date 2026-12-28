"""The research service: strategies, backtests, VORO and its calibrations."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.guided.ports import HttpInstrumentFinder
from aadhi_research.main import create_app
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.strategy.signing import HttpVersionSigner
from aadhi_research.voro.arbitrage import ArbitrageService, HttpQuoteFeed
from aadhi_research.voro.calibration import CalibrationService, PostgresCalibrationStore
from aadhi_research.voro.context_api import HttpEventFeed
from aadhi_research.voro.costs import PAPER_SCHEDULE, SCHEDULES, ScheduleBook
from aadhi_research.voro.learning import Cohort, Observation
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import HttpAccountPort, HttpMarketPort, HttpPassportPort
from aadhi_research.voro.releases import PostgresReleaseStore, ReleaseService
from aadhi_research.voro.service import VoroService
from aadhi_sdk.errors import ApiError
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


class NewerTests:
    """Repeats a guided start's tests on the newest generated prices, for its autopilot.

    The real backtest service makes every repeat. No strategy passes honestly on generated
    prices, so for a version named with ``passing`` the verdict of its repeat is stood in,
    with a result wide enough to hold among all that were tried, and nothing else. How the verdict follows from a run is proved in
    ``services/research/tests/test_backtests.py``.
    """

    def __init__(self) -> None:
        self.real: Any = None
        self.passing: set[str] = set()
        self.down = False
        self.made = 0

    async def monitor(self, tenant_id: str, backtest_id: str) -> Any:
        if self.down:
            raise ApiError.dependency_unavailable("The market data service")
        run = await self.real.monitor(tenant_id, backtest_id)
        self.made += 1
        if run.strategy_version_id not in self.passing:
            return run
        assessment = run.assessment.model_copy(update={"verdict": models.BacktestVerdict.PASSES_RESEARCH_GATE})  # fmt: skip
        figures = run.out_of_sample.model_copy(update={"max_drawdown_pct": Decimal(4), "return_pct": Decimal(80), "return_low_pct": Decimal(45)})  # fmt: skip
        return dataclasses.replace(run, assessment=assessment, out_of_sample=figures)


STAND_IN_SCHEDULE = dataclasses.replace(
    PAPER_SCHEDULE,
    version="paper-assumed@1+stand-in",
    stamp_duty_buy_rate=PAPER_SCHEDULE.stamp_duty_buy_rate + Decimal("0.0006"),
)
"""A second version of the simulated venue's cost schedule, six basis points dearer on a
purchase. It exists only on this platform, so that a governed model change has a version
to move to; no released schedule is like it."""


class HeldOutOrders(PostgresCalibrationStore):
    """Where a proposed model change reads the orders made after its calibration.

    A walk makes a handful of orders, not the thirty a holdout needs, and the simulated
    venue charges exactly what its schedule says. So for the workspaces named with
    ``stand_in``, forty purchases that cost what ``STAND_IN_SCHEDULE`` expects are added to
    what is read. How a holdout is judged is proved in
    ``services/research/tests/test_voro_model_changes.py``.
    """

    def __init__(self, database: Any) -> None:
        super().__init__(database)
        self._stood_in: set[str] = set()

    def stand_in(self, tenant_id: str) -> None:
        self._stood_in.add(tenant_id)

    async def window(
        self, tenant_id: str, cohort: Cohort, start: datetime, end: datetime
    ) -> list[Observation]:
        found = await super().window(tenant_id, cohort, start, end)
        if tenant_id not in self._stood_in or cohort.venue_id != "PAPER":
            return found
        turnover = Decimal(100000)
        cost = sum(STAND_IN_SCHEDULE.explicit_costs(["BUY"], turnover).values(), Decimal(0))
        return found + [
            Observation(
                cohort=cohort, side="BUY", turnover=turnover, executed_at=start,
                cost_model_version=PAPER_SCHEDULE.version, expected_explicit=None,
                actual_explicit=cost, expected_slippage=None, actual_slippage=None,
                intended_quantity=Decimal(100), executed_quantity=Decimal(100), simulated=True,
            )
            for _ in range(40)
        ]  # fmt: skip


async def start(kit: Kit) -> None:
    p, database, token = kit.platform, kit.db("research"), kit.tokens("research").token_for
    market = HttpMarketPort(kit.client("data"), token)
    runs, newer = GatePassingRuns(), NewerTests()
    passport = HttpPassportPort(kit.client("passport"), token)
    orders = HeldOutOrders(database)
    book = ScheduleBook(
        released={**SCHEDULES, ("PAPER", STAND_IN_SCHEDULE.version): STAND_IN_SCHEDULE}
    )
    releases = ReleaseService(
        PostgresReleaseStore(database), orders, passport, schedules=book, clock=p.market_clock
    )
    p.apps["research"] = create_app(
        trade_evidence=runs,
        voro=VoroService(
            PostgresCandidateStore(database), passport,
            market=market, accounts=HttpAccountPort(kit.client("ledger"), token),
            clock=p.market_clock, schedules=book, releases=releases,
        ),
        calibrations=CalibrationService(orders, market, clock=p.market_clock),
        releases=releases,
        arbitrage=ArbitrageService(
            HttpQuoteFeed("http://data", transport=kit.route("data")), orders,
            schedules=book, clock=p.market_clock,
        ),
        store=PostgresResearchStore(database),
        market=HttpMarketData("http://data", transport=kit.route("data")),
        events=HttpEventFeed("http://data", transport=kit.route("data")),
        guided_instruments=HttpInstrumentFinder("http://data", transport=kit.route("data")),
        token_verifier=kit.verifier(), clock=p.market_clock, service_token=token,
        guided_monitor=newer,
        version_signer=HttpVersionSigner(kit.client("passport"), token),
    )  # fmt: skip
    newer.real = p.apps["research"].state.backtests
    p.apps["research"].state.newer_tests = newer
    runs.real = p.apps["research"].state.backtests
    p.apps["research"].state.gate_passing_runs = runs
    p.apps["research"].state.held_out_orders = orders
