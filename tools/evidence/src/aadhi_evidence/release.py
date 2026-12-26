"""What each release gate is still missing, and what vetoes it.

    BETA        the simulated product for invited people
    PILOT       gate B: the paper product, in paid pilots
    LIVE        gate C: limited real execution for one approved combination
    EXPANSION   gate D: commercial expansion

Every requirement blocks the gate of its phase until it is proven. There is no score and no
average: one open item is enough. What only people can decide is in `docs/tracker/release.yaml`,
and what that file does not say is missing, never assumed.

The answer is advice to people. Nothing reads it to switch anything on, and
`aadhi_sdk.safety.LIVE_TRADING_ENABLED` stays a constant.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from aadhi_evidence import status, tracker

FILE = "release.yaml"
GATES = {"BETA": 1, "PILOT": 2, "LIVE": 3, "EXPANSION": 4}
"""Each gate and the last phase whose requirements it needs. A gate needs the earlier ones."""

VETOES = ("legal", "financial", "security", "safety", "tenant", "market", "evidence", "staffing")
"""The kinds of an open issue. Each one stops LIVE and EXPANSION, and no vote can overrule it."""

APPROVALS = {
    "legal": "Legal and regulatory approval",
    "market": "Approval of the broker, exchange and hosting",
    "market data": "The right to show market data to customers",
    "store": "Approval by the app stores",
    "security": "An independent penetration test",
    "risk": "An independent check of the risk rules and the ledger",
    "performance": "An independent check of trading results with real costs",
    "staffing": "Staffed support and incident cover",
}
"""What LIVE and EXPANSION need from people outside the build."""

SPECIFIED, IN_PROGRESS, FAIL, BLOCKED, PASS = "SPECIFIED", "IN_PROGRESS", "FAIL", "BLOCKED", "PASS"

_ISSUE = {"id", "kind", "what", "remediation", "owner", "found", "review_by", "requirements", "resolved"}  # fmt: skip
_RESOLVED = {"date", "by", "reference"}
_APPROVAL = {"kind", "by", "date", "expires", "reference"}
_EXCEPTION = {"requirement", "preferred", "reason", "accepted_by", "date", "review_by"}
_DECISION = {
    "gate", "outcome", "date", "vote", "dissent", "evidence_hash", "constraints", "remediation",
    "review_by", "rollback_owner",
}  # fmt: skip
_OPTIONAL = {"requirements", "resolved"}
_DATES = {"found", "date", "review_by", "expires"}
_MAY_BE_EMPTY = {"dissent", "constraints", "remediation"}
"""A decision must say that there was none, so the key is needed, but its text may be empty."""


@dataclass(frozen=True)
class Register:
    """`docs/tracker/release.yaml`: what people have found, approved, accepted and decided."""

    issues: list[dict[str, Any]] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    exceptions: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def open_issues(self) -> list[dict[str, Any]]:
        return [issue for issue in self.issues if not issue.get("resolved")]


def _entry(where: str, entry: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise tracker.TrackerError(f"{where}: an entry must be a table")
    if unknown := set(entry) - keys:
        raise tracker.TrackerError(f"{where}: unknown keys {sorted(unknown)}")
    for key in sorted(keys - _OPTIONAL):
        value = entry.get(key)
        if value is None or (key not in _MAY_BE_EMPTY and not str(value).strip()):
            raise tracker.TrackerError(f"{where}: {key} is missing")
        if key in _DATES and type(value) is not datetime.date:
            raise tracker.TrackerError(f"{where}: {key} must be a date")
    return entry


def _person(where: str, name: str) -> None:
    if not status.is_a_person(name):
        raise tracker.TrackerError(f"{where}: {name!r} is not a person outside the build")


def load(known: tracker.Tracker, folder: Path = tracker.TRACKER) -> Register:
    """Read and check the register. An incomplete entry is an error, not a warning."""
    path = folder / FILE
    if not path.exists():
        raise tracker.TrackerError(f"{path} is missing: without it nothing can be released")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    parts = {"issues": _ISSUE, "approvals": _APPROVAL, "exceptions": _EXCEPTION, "decisions": _DECISION}  # fmt: skip
    if set(data) != set(parts):
        raise tracker.TrackerError(f"{path}: needs exactly {sorted(parts)}")
    read = {
        part: [
            _entry(f"{FILE}, {part} {number}", entry, keys)
            for number, entry in enumerate(data[part] or [], start=1)
        ]
        for part, keys in parts.items()
    }
    register = Register(**read)
    if len({issue["id"] for issue in register.issues}) != len(register.issues):
        raise tracker.TrackerError(f"{FILE}: two issues have the same id")
    for issue in register.issues:
        where = f"{FILE}, {issue['id']}"
        if issue["kind"] not in VETOES:
            raise tracker.TrackerError(f"{where}: unknown kind {issue['kind']!r}")
        if unknown := set(issue.get("requirements") or ()) - set(known.requirements):
            raise tracker.TrackerError(f"{where}: no such requirement {sorted(unknown)}")
        if issue.get("resolved"):
            _entry(f"{where}, resolved", issue["resolved"], _RESOLVED)
            _person(f"{where}, resolved", issue["resolved"]["by"])
    for approval in register.approvals:
        if approval["kind"] not in APPROVALS:
            raise tracker.TrackerError(f"{FILE}: unknown approval {approval['kind']!r}")
        _person(f"{FILE}, approval {approval['kind']}", approval["by"])
    for exception in register.exceptions:
        if exception["requirement"] not in known.requirements:
            raise tracker.TrackerError(f"{FILE}: no such requirement {exception['requirement']}")
        _person(f"{FILE}, exception {exception['requirement']}", exception["accepted_by"])
    for decision in register.decisions:
        if decision["gate"] not in GATES or decision["outcome"] not in ("go", "narrow", "stop"):
            raise tracker.TrackerError(f"{FILE}: a decision needs a known gate and outcome")
        _person(f"{FILE}, decision {decision['gate']}", decision["rollback_owner"])
    return register


def register_status(requirement: str, evidence: status.Evidence, register: Register) -> str:
    """The state of one item in the words of Version 3.0 section 26."""
    level = evidence.requirement_level(requirement)
    if level == status.FAILING:
        return FAIL
    if any(requirement in (issue.get("requirements") or ()) for issue in register.open_issues()):
        return BLOCKED
    if level == status.SPECIFIED:
        return SPECIFIED
    claimed = evidence.known.requirements[requirement].status
    return PASS if evidence.tracker_status(requirement, level, claimed) == PASS else IN_PROGRESS


def missing(
    gate: str,
    evidence: status.Evidence,
    register: Register,
    today: datetime.date,
    bundle_hash: str = "",
) -> list[str]:
    """Everything that stops ``gate`` on this evidence. The gate is open only when it is empty."""
    last = GATES[gate]
    real = gate in ("LIVE", "EXPANSION")
    out = [f"VETO, evidence: {p}" for p in (*evidence.run_problems(), *evidence.false_claims())]
    out += [
        f"VETO, {issue['kind']}: {issue['id']}, {issue['what']}"
        for issue in register.open_issues()
        if real or issue["kind"] in ("security", "tenant", "evidence")
    ]
    accepted = {e["requirement"] for e in register.exceptions if e["review_by"] >= today}
    needed = status.TESTED if gate == "BETA" else status.PASS
    for requirement in evidence.known.requirements.values():
        if int(requirement.phase[0]) > last or requirement.id in accepted:
            continue
        level = evidence.tracker_status(
            requirement.id, evidence.requirement_level(requirement.id), requirement.status
        )
        if status.RANK[level] < status.RANK[needed]:
            out.append(f"{requirement.id} is {level}, and must be {needed}")
    if real:
        given = {a["kind"] for a in register.approvals if a["date"] <= today <= a["expires"]}
        out += [f"No record of: {what}" for kind, what in APPROVALS.items() if kind not in given]
    if gate != "BETA":
        decided = [d for d in register.decisions if d["gate"] == gate]
        latest = max(decided, key=lambda d: d["date"], default=None)
        if latest is None:
            out.append("The release board has not decided")
        elif latest["outcome"] != "go" or latest["review_by"] < today:
            out.append(f"The latest decision of the board ({latest['date']}) is no valid go")
        elif latest["evidence_hash"] != bundle_hash:
            out.append("The board decided on other evidence than this build's")
    return out


def summary(
    evidence: status.Evidence, register: Register, today: datetime.date, bundle_hash: str = ""
) -> dict[str, list[str]]:
    return {gate: missing(gate, evidence, register, today, bundle_hash) for gate in GATES}
