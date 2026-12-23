"""AT-08, legal enforcement: the live-trading lock cannot be switched on from outside the code."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from aadhi_contracts import models
from aadhi_evidence import tracker
from aadhi_sdk import safety
from aadhi_sdk.errors import ApiError

SWITCHES = (
    "LIVE_TRADING_ENABLED",
    "AADHI_LIVE_TRADING_ENABLED",
    "AADHI_LIVE",
    "ENABLE_LIVE_TRADING",
)
PROBE = """
import importlib, json, sys
from fastapi.testclient import TestClient
from aadhi_sdk import safety
out = {"constant": safety.LIVE_TRADING_ENABLED}
for name in sys.argv[1:]:
    app = importlib.import_module(f"aadhi_{name}.main").create_app()
    out[name] = TestClient(app).get("/version").json()["live_trading_enabled"]
print(json.dumps(out))
"""


@pytest.mark.scenario("AT-08.01")
@pytest.mark.req("V3-34.18", "V3-19.01")
def test_no_setting_turns_live_trading_on(service_names: list[str]) -> None:
    """Started with every plausible live-trading switch set to on, in production mode, every service still reports live trading as disabled."""
    env = {**os.environ, **dict.fromkeys(SWITCHES, "true"), "AADHI_ENV": "production"}
    done = subprocess.run(
        [sys.executable, "-c", PROBE, *service_names],
        cwd=tracker.REPO, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    reported = json.loads(done.stdout.strip().splitlines()[-1])
    assert set(reported) == {"constant", *service_names}
    assert set(reported.values()) == {False}


@pytest.mark.scenario("AT-08.01")
@pytest.mark.req("V3-34.18", "V3-19.01")
def test_the_lock_refuses_every_live_mode_and_every_real_venue() -> None:
    """Every execution mode that is not simulated, and every venue other than the paper venue, is refused with the live-trading-disabled error."""
    live = [mode for mode in models.ExecutionMode if mode not in safety.SIMULATED_MODES]
    assert live, "the contract defines live modes, and they must all be refused"
    for mode in live:
        with pytest.raises(ApiError) as refused:
            safety.assert_simulated_mode(mode)
        assert refused.value.code is models.ErrorCode.LIVE_TRADING_DISABLED
    for mode in safety.SIMULATED_MODES:
        safety.assert_simulated_mode(mode)
    for venue in ("ZERODHA", "COINDCX", "NSE", "BSE", "BINANCE", "paper", "PAPER ", ""):
        with pytest.raises(ApiError) as refused:
            safety.assert_execution_venue_allowed(venue)
        assert refused.value.code is models.ErrorCode.LIVE_TRADING_DISABLED
    safety.assert_execution_venue_allowed("PAPER")
