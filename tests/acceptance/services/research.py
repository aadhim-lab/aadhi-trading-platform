"""The research service: strategies, backtests, VORO and its calibrations."""

from __future__ import annotations

from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.main import create_app
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.voro.calibration import CalibrationService, PostgresCalibrationStore
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import HttpMarketPort, HttpPassportPort
from aadhi_research.voro.service import VoroService

from . import Kit


async def start(kit: Kit) -> None:
    p, database, token = kit.platform, kit.db("research"), kit.tokens("research").token_for
    market = HttpMarketPort(kit.client("data"), token)
    p.apps["research"] = create_app(
        voro=VoroService(
            PostgresCandidateStore(database), HttpPassportPort(kit.client("passport"), token),
            market=market, clock=p.market_clock,
        ),
        calibrations=CalibrationService(
            PostgresCalibrationStore(database), market, clock=p.market_clock
        ),
        store=PostgresResearchStore(database),
        market=HttpMarketData("http://data", transport=kit.route("data")),
        token_verifier=kit.verifier(),
    )  # fmt: skip
