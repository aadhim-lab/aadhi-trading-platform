"""AT-18, honest claims: nothing in the repository promises a profit.

The search covers every tracked text file: code, screens, API descriptions, documents and
brand copy. It looks for sentences that promise or predict gains. A sentence that says the
opposite ("not guaranteed", "do not claim") is what the rule asks for and passes.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
TEXT = {".py", ".ts", ".tsx", ".js", ".mjs", ".dart", ".md", ".json", ".yaml", ".yml", ".html",
        ".arb", ".csv", ".txt", ".toml", ".xml", ".swift", ".kt", ".plist", ".strings", ".svg"}  # fmt: skip
GAIN = r"(profits?|profitab(?:le|ly|ility)|returns|gains|income|earnings|winning trades)"
CLAIMS = [
    rf"\b(guarantee[sd]?|assured?|certain|promis(?:e|es|ed)|risk[- ]free|sure[- ]fire)\b[^.;|]{{0,40}}\b{GAIN}\b",
    rf"\b{GAIN}\b[^.;|]{{0,25}}\b(?:is|are|be)\s+(?:guaranteed|assured|certain|risk[- ]free)\b",
    r"\b(?:is|are|will be|proven|consistently|always|highly|reliably)\s+(?:\w+\s+)?profitable\b",
    r"\bprofitable (?:strateg(?:y|ies)|bots?|trades?|signals?|trading)\b",
    r"\b(?:beats?|outperforms?|beating|outperforming)\s+(?:the\s+)?(?:market|index|benchmark|nifty)\b",
    r"\b(?:never|cannot|can't|won't)\s+lose\b[^.;|]{0,20}\b(?:money|trade)",
    r"\b(?:make|earn|double|grow|multiply)\s+(?:you\s+)?(?:easy\s+|your\s+)?(?:money|capital|wealth)\b",
    r"\b\d{1,3}\s?%\s+(?:win(?:ning)?(?: rate)?|success(?: rate)?|accura(?:cy|te))\b",
    rf"\b\d{{1,3}}\s?%\s+(?:monthly|weekly|daily|annual|yearly|a (?:day|week|month|year))\s+(?:return|{GAIN})\b",
    r"\bzero[- ](?:risk|loss)\b",
]
CLAIM = re.compile("|".join(CLAIMS), re.IGNORECASE)
DENIAL = re.compile(
    r"\b(no|not|never|nor|nothing|without|cannot|can't|don't|doesn't|isn't|aren't|reject\w*|refus\w*|"
    r"unverified|forbid\w*|avoid|prevent|instead of|rather than)\b",
    re.IGNORECASE,
)
# Read and accepted one by one: what a user might type, and what the owner asked for.
QUOTED = {
    ("services/research/tests/test_api.py", "make money fast"),
    ("apps/web/src/lib/copy.ts", "None of these says a strategy will make money."),
    (
        "docs/adr/0019-strategies-as-data-backtest-realism-and-the-research-gate.md",
        "The owner wants strategies that are profitable and has been told that profit cannot be "
        "guaranteed; what the platform can do is refuse to call something good that is not.",
    ),
}


def claims(text: str) -> list[str]:
    """Sentences that promise a gain. The words before the claim, in the same sentence, may
    deny it."""
    found = []
    text = re.sub(r'\b(not|never)\s+"', r"\1 ", text)  # never "will be profitable"
    for sentence in re.split(r"(?<=[.!?])\s+|\n\s*\n|[|\"]", text):
        flat = " ".join(sentence.split())
        for match in CLAIM.finditer(flat):
            denied = DENIAL.search(flat[: match.start()]) or re.search(r"\bnot\b", match.group())
            if not denied:
                found.append(flat[:200])
    return found


@pytest.mark.at("AT-18")
@pytest.mark.req("V3-15.10", "V3-07.07")
@pytest.mark.scenario("AT-18.03")
def test_nothing_in_the_repository_claims_a_strategy_is_profitable() -> None:
    """The search finds each kind of claim when one is planted, leaves denials alone, and
    finds nothing in any tracked file."""
    for planted in (
        "Our momentum bot delivers guaranteed profits.",
        "Returns are guaranteed for every plan.",
        "This strategy is consistently profitable.",
        "Choose from 40 profitable strategies.",
        "AADHI beats the market.",
        "You will never lose money again.",
        "Double your capital with grid trading.",
        "95% win rate on NIFTY.",
        "Earn 12% monthly returns.",
        "Zero-risk arbitrage.",
    ):
        assert claims(planted), planted
    for honest in (
        "Nothing here is investment advice or a promise of returns.",
        "Do not claim that any strategy is or will be profitable.",
        "Research estimates, not expected or guaranteed returns.",
        "Profit or loss since the account opened.",
        "The API is designed for 99.9% monthly availability.",
    ):
        assert not claims(honest), honest

    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.splitlines()  # fmt: skip
    problems, read = [], 0
    for name in listed:
        path = REPO / name
        if path.suffix not in TEXT or not path.is_file() or path == Path(__file__).resolve():
            continue
        read += 1
        text = path.read_text("utf-8", errors="replace")
        problems += [f"{name}: {c}" for c in claims(text) if (name, c) not in QUOTED]
    assert read > 200
    assert not problems, "\n".join(problems)
