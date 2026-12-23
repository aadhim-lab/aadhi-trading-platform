"""The repository is public, so anyone can open a pull request that runs our workflows.

GitHub gives such a run a read-only token and no secrets, but only for the plain
`pull_request` event, and only while no workflow opts out of that. These rules keep it so:
no workflow may run on an event that hands secrets to a stranger's change, and a stored
secret may be read only by a job tied to a protected GitHub environment, in a workflow that
never runs for a pull request (docs/runbooks/secrets.md).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from .conftest import PLATFORM

pytestmark = [pytest.mark.req("V3-16.01"), pytest.mark.at("AT-10")]

WORKFLOWS = sorted((PLATFORM.parent / ".github" / "workflows").glob("*.y*ml"))
# Everything a workflow may start on. An event that is not here needs a decision first:
# pull_request_target, workflow_run and issue_comment run with secrets for a stranger.
SAFE_EVENTS = {"pull_request", "push", "workflow_dispatch", "schedule"}
READ_ONLY = {"read", "none"}
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)


def _events(workflow: dict[Any, Any]) -> set[str]:
    on = workflow.get("on", workflow.get(True))  # YAML reads a bare `on` as true
    return {on} if isinstance(on, str) else set(on)


def _stored_secrets(node: Any) -> set[str]:
    """Names of the stored secrets that the expressions in `node` read."""
    if isinstance(node, dict):
        return set().union(*(_stored_secrets(v) for v in node.values()), set())
    if isinstance(node, list):
        return set().union(*(_stored_secrets(v) for v in node), set())
    names: set[str] = set()
    for expression in EXPRESSION.findall(str(node)):
        found = re.findall(r"\bsecrets\s*\.\s*(\w+)", expression)
        # secrets['X'] and toJSON(secrets) cannot be checked by name, so they never pass.
        if len(re.findall(r"\bsecrets\b", expression)) != len(found):
            names.add("(all secrets)")
        names.update(found)
    return names - {"GITHUB_TOKEN"}


def problems(workflow: dict[Any, Any]) -> list[str]:
    found: list[str] = []
    events = _events(workflow)
    found += [f"runs on {event}" for event in sorted(events - SAFE_EVENTS)]
    outside_jobs = {k: v for k, v in workflow.items() if k != "jobs"}
    if _stored_secrets(outside_jobs):
        found.append("reads a stored secret outside a job")
    if "permissions" not in workflow:
        found.append("does not state its permissions")
    for name, job in workflow["jobs"].items():
        if job.get("secrets") == "inherit":
            found.append(f"{name} passes every secret on")
        if _stored_secrets(job):
            if "pull_request" in events:
                found.append(
                    f"{name} reads a stored secret in a workflow that runs for pull requests"
                )
            if "environment" not in job:
                found.append(f"{name} reads a stored secret without a protected environment")
    if "pull_request" in events:
        for scope in (workflow.get("permissions"), *(j.get("permissions") for j in workflow["jobs"].values())):  # fmt: skip
            granted = {scope} if isinstance(scope, str) else set((scope or {}).values())
            if granted - READ_ONLY - {"read-all"}:
                found.append("asks for write access in a workflow that runs for pull requests")
    return found


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_a_pull_request_from_outside_cannot_reach_a_secret(path: Path) -> None:
    assert problems(yaml.safe_load(path.read_text())) == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("on: pull_request_target\npermissions: {}\njobs: {a: {}}", "runs on pull_request_target"),
        ("on: [workflow_run]\npermissions: {}\njobs: {a: {}}", "runs on workflow_run"),
        ("on: push\njobs: {a: {}}", "does not state its permissions"),
        ("on: push\npermissions: {}\nenv: {K: '${{ secrets.K }}'}\njobs: {a: {}}", "outside a job"),
        ("on: push\npermissions: {}\njobs: {a: {env: {K: '${{ secrets.K }}'}}}", "without a protected environment"),
        ("on: push\npermissions: {}\njobs: {a: {env: {K: '${{ toJSON(secrets) }}'}}}", "without a protected environment"),
        ("on: push\npermissions: {}\njobs: {a: {secrets: inherit}}", "passes every secret on"),
        ("on: pull_request\npermissions: {}\njobs: {a: {environment: production, env: {K: '${{ secrets.K }}'}}}", "runs for pull requests"),
        ("on: pull_request\npermissions: {contents: write}\njobs: {a: {}}", "write access"),
        ("on: pull_request\npermissions: write-all\njobs: {a: {}}", "write access"),
    ],
)  # fmt: skip
def test_the_rule_catches_each_way_to_leak(text: str, reason: str) -> None:
    assert any(reason in problem for problem in problems(yaml.safe_load(text)))


def test_a_protected_deployment_job_is_allowed() -> None:
    text = "on: workflow_dispatch\npermissions: {contents: read}\njobs: {a: {environment: production, env: {K: '${{ secrets.K }}'}}}"  # fmt: skip
    assert problems(yaml.safe_load(text)) == []
