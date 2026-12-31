"""Guard: no live orders (execution plan rule 1; Version 3.0 sections 1.2, 5.1 and 30).

Evidence for V3-05.08 (nothing but the execution service can reach an order endpoint; here,
nothing at all can) and V3-19.01 (no unauthorised live features).
"""

from __future__ import annotations

import ast
import re

import pytest

from ._files import REPO, read, rel, source_files

pytestmark = [pytest.mark.req("V3-05.08", "V3-19.01"), pytest.mark.at("AT-08")]

# Order-entry endpoints and trading SDKs of real brokers and exchanges. Market-data and file
# formats are allowed; anything that can place, change or cancel a real order is not.
FORBIDDEN_PATTERNS = {
    r"api\.kite\.trade/orders": "Zerodha Kite order endpoint",
    r"\bkiteconnect\b": "Zerodha Kite Connect SDK",
    r"\bplace_order\s*\(": "broker SDK order call",
    r"\bmodify_order\s*\(": "broker SDK order call",
    r"/exchange/v1/orders": "CoinDCX order endpoint",
    r"/exchange/v1/derivatives": "CoinDCX derivatives endpoint",
    r"/sapi/v1/order\b": "WazirX order endpoint",
    r"/api/v3/order\b": "Binance order endpoint",
    r"/fapi/v1/order\b": "Binance futures order endpoint",
    r"/0/private/AddOrder": "Kraken order endpoint",
    r"api\.exchange\.coinbase\.com/orders": "Coinbase order endpoint",
    r"api\.upstox\.com/v\d/order": "Upstox order endpoint",
    r"api\.dhan\.co/orders": "Dhan order endpoint",
    r"apiconnect\.angel(broking|one)\.in/.*/order": "Angel One order endpoint",
    r"api(-t\d)?\.fyers\.in/api/v\d/orders": "FYERS order endpoint",
    r"api\.alpaca\.markets/v\d/orders": "Alpaca order endpoint",
    r"\bimport\s+ccxt\b|\bfrom\s+ccxt\b|['\"]ccxt['\"]": "ccxt trading library",
    r"\bwithdraw(al)?s?/?(create|request)\b": "withdrawal call",
}
# Where an execution venue may be implemented or used.
EXECUTION_ALLOWED = ("adapters/paper/", "services/oms/", "packages/sdk/python/")
SAFETY_MODULE = "packages/sdk/python/src/aadhi_sdk/safety.py"


def test_no_real_order_endpoint_or_trading_sdk_anywhere() -> None:
    problems = []
    for path in source_files(include_config=True):
        text = read(path)
        for pattern, what in FORBIDDEN_PATTERNS.items():
            if re.search(pattern, text, flags=re.IGNORECASE):
                problems.append(f"{rel(path)}: {what}")
    assert not problems, "live trading code is not allowed:\n  " + "\n  ".join(problems)


def test_only_the_paper_adapter_and_the_order_manager_touch_execution_venues() -> None:
    problems = []
    for path in source_files():
        if path.suffix != ".py" or rel(path).startswith(EXECUTION_ALLOWED):
            continue
        if re.search(r"\bExecutionVenue\b", read(path)):
            problems.append(rel(path))
    assert not problems, f"ExecutionVenue used outside {EXECUTION_ALLOWED}: {problems}"


def test_only_the_paper_adapter_may_declare_an_execution_kind() -> None:
    for folder in sorted((REPO / "adapters").iterdir()):
        if not folder.is_dir():
            continue
        init = folder / "src" / f"aadhi_adapter_{folder.name}" / "__init__.py"
        kind = re.search(r'^KIND = "([A-Z_]+)"', read(init), flags=re.MULTILINE)
        assert kind, f"{rel(init)} must declare KIND"
        if folder.name == "paper":
            assert kind.group(1) == "EXECUTION_SIMULATED"
        else:
            assert kind.group(1) in {"MARKET_DATA", "IMPORT"}, (
                f"adapters/{folder.name} may not execute orders"
            )


def test_the_live_lock_is_a_literal_false_set_in_one_place() -> None:
    tree = ast.parse(read(REPO / SAFETY_MODULE))
    assigned = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "LIVE_TRADING_ENABLED"
    ]
    assert len(assigned) == 1
    value = assigned[0].value
    assert isinstance(value, ast.Constant) and value.value is False

    venues = re.search(
        r"ALLOWED_EXECUTION_VENUES: Final = frozenset\(\{(.+?)\}\)", read(REPO / SAFETY_MODULE)
    )
    assert venues and venues.group(1) == '"PAPER"'

    setters = []
    for path in source_files(include_config=True):
        if rel(path) == SAFETY_MODULE:
            continue
        text = read(path)
        if re.search(r"LIVE_TRADING_ENABLED\s*(:[^=\n]+)?=(?!=)", text):
            setters.append(rel(path))
        if re.search(
            r"(environ|getenv|settings|config)[^\n]{0,40}LIVE_TRADING", text, flags=re.IGNORECASE
        ):
            setters.append(rel(path))
    assert not setters, f"the live-trading lock may only be changed in {SAFETY_MODULE}: {setters}"


def test_research_replay_and_ai_code_cannot_import_the_order_manager_or_adapters() -> None:
    """Version 3.0 section 5.1: research, replay, AI and signal code cannot reach execution."""
    walled_off = ("services/research/", "services/replay/", "services/passport/", "services/ingress/",
                  "services/tca/", "services/data/", "services/ledger/", "services/control/",
                  "services/assistant/")  # fmt: skip
    problems = []
    for path in source_files():
        if path.suffix != ".py" or not rel(path).startswith(walled_off) or "/tests/" in rel(path):
            continue
        for node in ast.walk(ast.parse(read(path))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name.startswith(("aadhi_oms", "aadhi_adapter_paper")):
                    problems.append(f"{rel(path)} imports {name}")
    assert not problems, "\n".join(problems)
