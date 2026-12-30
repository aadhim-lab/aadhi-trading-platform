"""Nobody is left with a refusal they cannot read (ADR 0093).

Every check of the risk service that can refuse an order has a name and a way out in plain
words, on the web and on the phone, and both say the same.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RISK = ROOT / "services/risk/src/aadhi_risk"
WEB = ROOT / "apps/web/src/lib/copy.ts"
PHONE = ROOT / "apps/mobile/lib/src/strings.dart"

ADDED = re.compile(r'\badd\(\s*"([a-z_]+)"')
"""A check that is named where it is made."""
CHOSEN = {
    "budgets.py": re.compile(r'^\s*\("([a-z_]+_budget)",', re.MULTILINE),
    "contracts.py": re.compile(r'"(cover_kept|option_sale_covered)"'),
}
"""Checks whose name is taken from a list or a condition."""


def checks() -> set[str]:
    found: set[str] = set()
    for path in RISK.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name in ("engine.py", *CHOSEN):
            found |= set(ADDED.findall(text))
        if path.name in CHOSEN:
            found |= set(CHOSEN[path.name].findall(text))
    return found


def web(name: str) -> dict[str, str]:
    text = WEB.read_text(encoding="utf-8")
    block = text[text.index(f"const {name}: ") :]
    return dict(re.findall(r'^  (\w+): "(.*)",$', block[: block.index("\n};")], re.MULTILINE))


def phone(name: str) -> dict[str, str]:
    text = PHONE.read_text(encoding="utf-8")
    block = text[text.index(f" {name}(String check) =>") :]
    found = re.findall(r"""'(\w+)' =>\s*(?:'([^']*)'|"([^"]*)"),""", block[: block.index("\n  };")])
    return {check: one or other for check, one, other in found}


def test_the_checks_are_found() -> None:
    found = checks()
    assert {"max_order_notional", "venue_budget", "cover_kept", "mandate_scope"} <= found
    assert len(found) > 55


@pytest.mark.req("V3-04.06")
def test_every_check_has_a_name_and_a_way_out() -> None:
    for words in (web("RISK_CHECK"), web("RISK_CHECK_HELP")):
        assert checks() - set(words) == set()
        assert all(words.values())


def test_the_phone_says_the_same() -> None:
    assert phone("riskCheck") == web("RISK_CHECK")
    assert phone("riskCheckHelp") == web("RISK_CHECK_HELP")
