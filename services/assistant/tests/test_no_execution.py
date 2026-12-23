"""The assistant cannot reach execution: proven from its source, not from its behaviour.

Evidence for V3-09.01 (never submits venue orders), V3-09.08 (cannot waive deterministic
rules), V3-09.09 (read-only) and V3-05.04 (the intelligence plane is apart from trading).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from aadhi_assistant import evidence
from aadhi_assistant.agents import AGENTS
from aadhi_contracts import operations

pytestmark = [
    pytest.mark.at("AT-11"),
    pytest.mark.req("V3-09.01", "V3-09.08", "V3-09.09", "V3-05.04"),
]

SOURCE = Path(evidence.__file__).parent
WRITES = {"post", "put", "patch", "delete", "request", "send", "stream"}


def trees() -> list[tuple[str, ast.AST]]:
    return [(p.name, ast.parse(p.read_text(encoding="utf-8"))) for p in sorted(SOURCE.glob("*.py"))]


def test_no_module_imports_the_order_manager_an_adapter_or_another_service() -> None:
    allowed = ("aadhi_assistant", "aadhi_sdk", "aadhi_contracts")
    for name, tree in trees():
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for module in modules:
                if module.startswith("aadhi"):
                    assert module.startswith(allowed), f"{name} imports {module}"


def test_the_only_http_call_to_the_platform_is_a_get() -> None:
    """No module calls a writing HTTP method on anything. The one call that leaves for the
    platform is ``Reader.get``; the model provider goes through its own client library."""
    for name, tree in trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                target = node.func.value
                if isinstance(target, ast.Name) and target.id == "router":
                    continue  # this service's own route, not a call it makes
                assert node.func.attr not in WRITES, (
                    f"{name} line {node.lineno}: .{node.func.attr}("
                )
    uses_httpx = {
        name for name, tree in trees()
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        and "httpx" in (getattr(node, "module", None) or "") + "".join(a.name for a in node.names)
    }  # fmt: skip
    assert uses_httpx == {"evidence.py", "main.py", "service.py"}


def test_every_read_is_a_public_get_of_another_service_and_no_agent_has_any_other() -> None:
    by_id = {operation.operation_id: operation for operation in operations.OPERATIONS}
    for name in evidence.READS:
        operation = by_id[name]
        assert (
            operation.method == "GET" and not operation.internal and operation.owner != "assistant"
        )
    for agent in AGENTS.values():
        assert set(agent.reads) <= evidence.READS
        assert not hasattr(agent, "tools") and not hasattr(agent, "act")


async def test_the_reader_refuses_an_operation_that_is_not_on_its_list() -> None:
    reader = evidence.Reader({}, "Bearer x")
    for name in ("createOrder", "cancelOrder", "resumeHalt", "updateRiskPolicy", "getOrder"):
        with pytest.raises(RuntimeError, match="not a read this service may make"):
            await reader.get(name, what="x")


def test_the_service_never_takes_an_identity_of_its_own() -> None:
    """A service token reaches every account of a tenant. The assistant never asks for one."""
    for path in sorted(SOURCE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for name in ("ServiceTokenClient", "SERVICE_SECRET", "service_secret", "token_for"):
            assert name not in text, f"{path.name} mentions {name}"
