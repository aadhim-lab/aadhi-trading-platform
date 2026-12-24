"""Decision records: the folder is the index (docs/adr/0036-no-shared-lists.md)."""

from __future__ import annotations

import re
from pathlib import Path

ADR = Path(__file__).resolve().parents[2] / "docs" / "adr"
STATUS = re.compile(r"^Status: (Accepted|Proposed|Superseded by \d{4})\b")


def test_every_decision_record_has_its_own_number_a_title_and_a_status() -> None:
    """The name is NNNN-subject.md, no number is used twice, the first line is
    "# NNNN. Title" and the third says whether the record holds."""
    problems, taken = [], {}
    for path in sorted(ADR.glob("*.md")):
        if path.name == "README.md":
            continue
        name = re.fullmatch(r"(\d{4})-[a-z0-9-]+\.md", path.name)
        if name is None:
            problems.append(f"{path.name}: the name is not NNNN-subject.md")
            continue
        number = name[1]
        if number in taken:
            problems.append(f"{path.name}: {number} is taken by {taken[number]}")
        taken[number] = path.name
        lines = [*path.read_text(encoding="utf-8").splitlines(), "", "", ""]
        if not lines[0].startswith((f"# {number}. ", f"# {number}: ")):
            problems.append(f"{path.name}: the first line is not '# {number}. Title'")
        if not STATUS.match(lines[2]):
            problems.append(f"{path.name}: the third line is not a status")
    assert taken, "no decision records found"
    assert not problems, "\n".join(problems)
