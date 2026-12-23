"""The incident runbooks cover what Version 3.0 section 17 names, and what they tell a
person to use at a bad moment exists."""

from __future__ import annotations

import re

import pytest

from .conftest import PLATFORM

pytestmark = [pytest.mark.req("V3-17.14"), pytest.mark.at("AT-10")]

REPO = PLATFORM.parent
RUNBOOKS = REPO / "docs" / "runbooks"
TEXT = (RUNBOOKS / "incidents.md").read_text(encoding="utf-8")
SECTIONS = {
    part.split("\n", 1)[0].strip(): part.split("\n", 1)[1] for part in TEXT.split("\n## ")[1:]
}
NAMED = {
    "broker outage": "Broker or venue outage",
    "uncertain order": "Uncertain order",
    "stale feed": "Stale market data",
    "loss breach": "Loss limit breached",
    "data leak": "Data leak or stolen access",
    "AI outage": "AI or research outage",
    "failover": "Failover: the server is lost",
    "app failure": "App or service failure",
}


@pytest.mark.parametrize("title", NAMED.values(), ids=NAMED.keys())
def test_every_named_incident_has_a_complete_section(title: str) -> None:
    for step in ("Notice", "First", "Put right", "Over when"):
        assert f"- **{step}**: " in SECTIONS[title], f"{title} does not say: {step}"


def test_what_the_runbooks_point_to_exists() -> None:
    for runbook in sorted(RUNBOOKS.glob("*.md")):
        text = runbook.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([\w./-]+\.md)\)", text):
            assert (RUNBOOKS / link).exists(), f"{runbook.name} links to {link}"
        for script in re.findall(r"(?:/opt/aadhi/repo/)?(platform/[\w/-]+\.sh)", text):
            assert (REPO / script).exists(), f"{runbook.name} names {script}"
    assert "Rebuild on a new server" in (RUNBOOKS / "backups.md").read_text(encoding="utf-8")


def test_an_uncertain_order_is_never_sent_again() -> None:
    assert "Never place it again" in SECTIONS["Uncertain order"]
