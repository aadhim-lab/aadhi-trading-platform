"""The three results of a replay, kept apart: expected, actual and hypothetical.

Version 3.0 section 27.3 asks that they are shown separately. Here they are separate
things, not one list with a flag:

- EXPECTED is what the signed record says the decision forecast when it was made.
- ACTUAL is what the signed record says happened afterwards: orders, fills and whether the
  books were reconciled. It has no place for an amount of money, so a figure the replay
  worked out cannot end up in it.
- HYPOTHETICAL is what the replay worked out. It did not happen.

Each carries its kind, the fixed words to show beside it, and ``simulated``. ``render_csv``
writes the same three as rows of a report, with the kind and the words on every row, and
the sharing notice first on every row when the record's prices are not for sharing.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from typing import Any, Final

__all__ = ["COUNTERFACTUAL_LABEL", "LABELS", "REPORT_COLUMNS", "build", "render_csv"]

LABELS: Final[Mapping[str, str]] = {
    "EXPECTED": "Expected when decided: a forecast, not a result",
    "ACTUAL": "Actual, as recorded",
    "HYPOTHETICAL": "Hypothetical: a re-run, not a result",
}
COUNTERFACTUAL_LABEL: Final = "Hypothetical: an alternative, not a result"
_FIGURES: Final = ("gross_edge", "net_edge", "conservative_net_edge")
_AFTERWARDS: Final = ("ORDER_STATE", "FILL", "RECONCILED")
_RECONCILIATION: Final = frozenset({"RECONCILED", "EXCEPTION"})
REPORT_COLUMNS: Final = (
    "sharing_notice", "replay_id", "decision_id", "replay_status", "result_kind", "label", "basis", "available",
    "absence_reason", "decision_code", *_FIGURES, "order_refs", "order_state", "fill_refs",
    "reconciliation_status", "outcome_ref", "statement", "simulated",
)  # fmt: skip
_FORMULA_START: Final = ("=", "+", "-", "@", "\t", "\r")


def _money(value: Any) -> dict[str, str] | None:
    if not isinstance(value, Mapping) or value.get("amount") is None:
        return None
    return {"amount": str(value["amount"]), "currency": str(value.get("currency"))}


def _figures(source: Mapping[str, Any] | None) -> dict[str, Any]:
    return {name: _money((source or {}).get(name)) for name in _FIGURES}


def _afterwards(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, Mapping[str, Any]]]:
    """Order, fill and reconciliation events in order, each with its latest correction."""
    corrected: dict[int, Mapping[str, Any]] = {}
    for event in events:
        target = event.get("supersedes_sequence")
        if event.get("event_type") == "CORRECTION" and isinstance(target, int):
            corrected[target] = (event.get("payload") or {}).get("payload") or {}
    found = []
    for event in events:
        if event.get("event_type") in _AFTERWARDS:
            sequence = event.get("sequence")
            payload = corrected.get(sequence) if isinstance(sequence, int) else None
            found.append((str(event["event_type"]), payload or event.get("payload") or {}))
    return found


def _unique(values: Sequence[Any]) -> list[str]:
    return list(dict.fromkeys(str(v) for v in values if v is not None))


def _actual(events: Sequence[Mapping[str, Any]], trusted: bool) -> dict[str, Any]:
    lane: dict[str, Any] = {
        "kind": "ACTUAL",
        "label": LABELS["ACTUAL"],
        "available": trusted,
        "absence_reason": None if trusted else "UNVERIFIABLE",
        "order_refs": [],
        "order_state": None,
        "fill_refs": [],
        "reconciliation_status": None,
        "outcome_ref": None,
        "statement": "The signed record did not verify, so what it says happened is not shown.",
        "simulated": True,
    }
    if not trusted:
        return lane
    later = _afterwards(events)
    orders = [p for kind, p in later if kind == "ORDER_STATE"]
    fills = [p for kind, p in later if kind == "FILL"]
    reconciled = [p for kind, p in later if kind == "RECONCILED"]
    lane["order_refs"] = _unique([p.get("order_id") for p in orders])
    lane["fill_refs"] = _unique([p.get("fill_id") for p in fills])
    if orders and orders[-1].get("state") is not None:
        lane["order_state"] = str(orders[-1]["state"])
    if reconciled:
        status = str(reconciled[-1].get("status"))
        lane["reconciliation_status"] = status if status in _RECONCILIATION else None
        ref = reconciled[-1].get("outcome_ref")
        lane["outcome_ref"] = None if ref is None else str(ref)
    if not (orders or fills or reconciled):
        lane["statement"] = "No order, fill or reconciliation is recorded for this decision."
    else:
        compared = lane["reconciliation_status"] or "not yet compared"
        lane["statement"] = (
            f"Recorded after the decision: {len(lane['order_refs'])} order(s), "
            f"last state {lane['order_state'] or 'not recorded'}; "
            f"{len(lane['fill_refs'])} fill(s); books {compared}. "
            "Amounts are in the reconciled books, not in a replay."
        )
    return lane


def build(
    events: Sequence[Mapping[str, Any]],
    *,
    trusted: bool,
    original_decision_code: str | None,
    replayed: Mapping[str, Any] | None,
    replayed_decision_code: str | None,
    unverifiable_reason: str | None,
    counterfactual: bool = False,
) -> dict[str, Any]:
    """The three results for one replay.

    ``events`` is the decision's chain, ``trusted`` whether its signatures held, and
    ``replayed`` the candidate the re-run produced, or None when it could not be re-run.
    """
    first = events[0] if events else {}
    recorded: Mapping[str, Any] = first.get("payload") or {}
    is_candidate = first.get("event_type") == "CANDIDATE_ADMITTED"

    expected_there = trusted and is_candidate
    expected = {
        "kind": "EXPECTED",
        "label": LABELS["EXPECTED"],
        "available": expected_there,
        "absence_reason": None
        if expected_there
        else "UNVERIFIABLE"
        if not trusted
        else "NOT_PROVIDED",
        "decision_code": original_decision_code if expected_there else None,
        **_figures(recorded if expected_there else None),
        "statement": (
            "What the signed record says the decision expected when it was made."
            if expected_there
            else "The signed record cannot be relied on for what the decision expected."
        ),
        "simulated": True,
    }

    rerun = trusted and replayed is not None
    hypothetical = {
        "kind": "HYPOTHETICAL",
        "label": COUNTERFACTUAL_LABEL if counterfactual else LABELS["HYPOTHETICAL"],
        "basis": "COUNTERFACTUAL" if counterfactual else "RERUN_OF_RECORDED_INPUTS",
        "available": rerun,
        "absence_reason": None if rerun else (unverifiable_reason or "UNVERIFIABLE"),
        "decision_code": replayed_decision_code if rerun else None,
        **_figures(replayed if rerun else None),
        "statement": (
            "The decision could not be re-run, so no figure is given. It is never a guess."
            if not rerun
            else "The recorded rules run on an alternative, with only what was recorded at the "
            "time. It did not happen and nothing was traded on it."
            if counterfactual
            else "The recorded rules run again on the recorded inputs. "
            "It did not happen and nothing was traded on it."
        ),
        "simulated": True,
    }
    return {"expected": expected, "actual": _actual(events, trusted), "hypothetical": hypothetical}


def _cell(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, Mapping):
        value = f"{value['amount']} {value['currency']}"
    elif isinstance(value, list | tuple):
        value = " ".join(str(v) for v in value)
    text = "" if value is None else str(value)
    # A spreadsheet must never run a cell as a formula.
    return "'" + text if text.startswith(_FORMULA_START) else text


def render_csv(job: Mapping[str, Any]) -> bytes:
    """One row per result. A row cannot be read without its kind, label and ``simulated``."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(REPORT_COLUMNS)
    for name in ("expected", "actual", "hypothetical"):
        lane = job["results"][name]
        row = {
            **lane,
            "replay_id": job["replay_id"],
            "decision_id": job["decision_id"],
            "replay_status": job["status"],
            "result_kind": lane["kind"],
            # On every row, and first, so no row can be passed on without it.
            "sharing_notice": job.get("sharing_notice"),
        }
        writer.writerow([_cell(row.get(column)) for column in REPORT_COLUMNS])
    return out.getvalue().encode("utf-8")
