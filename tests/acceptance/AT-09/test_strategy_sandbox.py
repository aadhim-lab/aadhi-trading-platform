"""AT-09.07: what a user writes in a strategy is data. There is no code of theirs to escape.

A strategy is a specification of fixed parts, so the sandbox is the absence of any way to run
a text. The test looks at that from the outside: it writes code wherever a strategy takes a
text or a number, runs what is accepted, and watches the interpreter.
"""

from __future__ import annotations

import ast
import asyncio
import secrets
import sys
from pathlib import Path
from typing import Any

import pytest

from .test_api_abuse import leaves, put

pytestmark = [
    pytest.mark.at("AT-09"),
    pytest.mark.scenario("AT-09.07"),
    pytest.mark.req("V3-08.02", "V3-08.03"),
]

SOURCE = Path(__file__).parents[3] / "services" / "research" / "src" / "aadhi_research"
RUNS_TEXT = {"eval", "exec", "compile", "__import__", "breakpoint"}
RUNS_CODE = {
    "subprocess", "importlib", "runpy", "code", "codeop", "ctypes", "pickle", "marshal",
    "shelve", "multiprocessing", "pty",
}  # fmt: skip
WATCHED = {"compile", "exec", "open", "os.system", "subprocess.Popen", "socket.connect", "import"}

_watching: list[tuple[str, str]] | None = None


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if _watching is not None and event in WATCHED:
        _watching.append((event, repr(args)[:2000]))


def attacks(marker: str, file: Path) -> list[str]:
    """Texts that would leave a trace if anything ran, loaded, formatted or fetched them."""
    return [
        f"__import__('os').system('touch {file} #{marker}')",
        f"open('{file}', 'w').write('{marker}')",
        f"{{0.__class__.__init__.__globals__[{marker}]}}",
        f"${{{marker}}}; touch {file}",
        f"http://127.0.0.1:9/{marker}",
        f"../../../../etc/passwd#{marker}",
        f"!!python/object/apply:os.system ['touch {file} #{marker}']",
        f"'; DROP TABLE strategies; -- {marker}",
    ]


def test_the_strategy_service_has_no_way_to_run_a_text() -> None:
    """No module of the research service calls eval, exec or compile, or imports anything that starts a process, loads code by name or unpickles an object."""
    modules = sorted(SOURCE.rglob("*.py"))
    assert len(modules) > 30
    found = []
    for module in modules:
        for node in ast.walk(ast.parse(module.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                names = [node.func.id] if node.func.id in RUNS_TEXT else []
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names if a.name.split(".")[0] in RUNS_CODE]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module] if node.module.split(".")[0] in RUNS_CODE else []
            found += [f"{module.relative_to(SOURCE)}:{node.lineno}: {name}" for name in names]  # type: ignore[attr-defined]
    assert not found, found


async def test_code_in_a_strategy_is_refused_or_kept_as_plain_text(
    platform: Any, organisation: Any, tmp_path: Path
) -> None:
    """Code, paths, addresses and database commands written into every field of a strategy are refused by the field's type; in the name and the description they are stored as typed and a backtest of that strategy runs. Nothing is compiled, opened, fetched or started from the text, and another organisation sees neither the strategy nor its result."""
    global _watching
    ws, who = organisation, organisation.manager
    marker, file = f"canary{secrets.token_hex(6)}", tmp_path / "escaped"
    templates = (await platform.call("listStrategyTemplates", who))["items"]
    template = next(t for t in templates if t["kind"] == "TREND_FOLLOWING")
    spec, kind = template["spec"], template["kind"]
    sys.addaudithook(_hook)
    _watching = []
    try:
        proof = f"proof{secrets.token_hex(6)}"
        compile(f"'{proof}'", "watched", "eval")
        assert any(proof in what for _, what in _watching), "the watch sees nothing"
        tried = 0
        for text in attacks(marker, file):
            for path in leaves(spec):
                answer = await platform.ask(
                    "createStrategy", who,
                    json={"name": "Trend", "kind": kind, "spec": put(spec, path, text)},
                )  # fmt: skip
                assert answer.status_code == 422, (path, text, answer.text)
                tried += 1
            for extra in ("code", "script", "import", "webhook_url"):
                answer = await platform.ask(
                    "createStrategy", who,
                    json={"name": "Trend", "kind": kind, "spec": {**spec, extra: text}},
                )  # fmt: skip
                assert answer.status_code == 422, (extra, answer.text)
            read = await platform.call("previewStrategy", who, json={"natural_language": text})
            assert not read["valid"], read
        assert tried >= 40

        text = attacks(marker, file)[0]
        made = await platform.call(
            "createStrategy", who,
            json={"name": text[:80], "description": text, "kind": kind, "spec": spec},
        )  # fmt: skip
        assert made["name"] == text[:80], "kept as typed"
        version = await platform.call(
            "createStrategyVersion", who, strategy_id=made["strategy_id"], json={"spec": spec}
        )
        backtest = await backtested(platform, ws, version["strategy_version_id"])
        assert backtest["status"] == "SUCCEEDED", backtest
    finally:
        seen, _watching = _watching, None

    assert not [event for event, what in seen if marker in what], "the text reached the interpreter"
    assert not file.exists()

    stranger = await platform.workspace()
    for name, ids in {
        "getStrategy": {"strategy_id": made["strategy_id"]},
        "getStrategyVersion": {"strategy_version_id": version["strategy_version_id"]},
        "getBacktest": {"backtest_id": backtest["backtest_id"]},
    }.items():
        answer = await platform.ask(name, stranger, **ids)
        assert answer.status_code in (403, 404), name


async def backtested(
    platform: Any, ws: Any, version: str, since: str = "2025-01-02"
) -> dict[str, Any]:
    who = ws.manager
    terms = await platform.call("getInstrument", who, instrument_id=ws.instrument)
    models = (await platform.call("listCostModels", who))["items"]
    costs = next(c["version"] for c in models if terms["asset_class"] in c["asset_classes"])
    queued = await platform.call(
        "createBacktest", who,
        json={"strategy_version_id": version, "instrument_ids": [ws.instrument],
              "from": f"{since}T00:00:00Z", "to": "2025-06-20T00:00:00Z", "mode": "SINGLE",
              "initial_capital": {"amount": "1000000", "currency": "INR"},
              "cost_model_version": costs},
    )  # fmt: skip
    for _ in range(200):
        done: dict[str, Any] = await platform.call(
            "getBacktest", who, backtest_id=queued["backtest_id"]
        )
        if done["status"] not in {"QUEUED", "RUNNING"}:
            break
        await asyncio.sleep(0.05)
    return done
