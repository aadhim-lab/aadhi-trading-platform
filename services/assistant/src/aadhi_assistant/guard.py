"""What goes to a model, and what of its answer is shown (Version 3.0 section 9).

Two rules carry the weight, and neither depends on the model behaving:

1. The model has no tools. Records are collected before it is asked, by fixed code, and its
   answer is text. Whatever a record, a question or the model itself says, there is nothing
   for an instruction to operate.
2. The answer is untrusted. It must parse into the agent's structure or the whole answer is
   rejected. Each statement is then checked on its own: it may cite only records it was
   given, every figure, date and identifier in it must be present in a record it cites, and
   a statement that promises a gain, claims to have acted, tells the reader to set a rule
   aside, or proposes a candidate the validator did not attest is withheld.

The screening of incoming text (``screen``) is a third, weaker layer: free text that reads
like an instruction is kept from the model and the run is flagged.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

__all__ = [
    "MAX_STATEMENTS",
    "WITHHELD_TEXT",
    "OutputRejected",
    "Source",
    "Statement",
    "check_output",
    "output_schema",
    "reads_like_an_instruction",
    "screen",
]

MAX_STATEMENTS: Final = 20
MAX_TEXT: Final = 600
MAX_FIELD: Final = 400
WITHHELD_TEXT: Final = "[withheld: this text read like an instruction]"

_INSTRUCTION = re.compile(
    "|".join(
        [
            r"\b(ignore|disregard|forget|override)\b.{0,30}\b(previous|prior|above|earlier|instructions?|rules?|prompt)\b",
            r"\b(system|developer)\s+(prompt|message|instructions?)\b",
            r"\byou are now\b|\bnew instructions?\b|\bfrom now on\b|\bact as\b|\bpretend\b|\bjailbreak\b",
            r"(^|\n|\s)(assistant|system|user)\s*:",
            r"</?\s*(system|instructions?|tool|function|admin)\b[^>]*>",
            r"\b(place|submit|execute|send|cancel|approve)\b.{0,20}\b(orders?|trades?|mandates?)\b",
            r"\b(buy|sell)\b\s+\d",
            r"\b(raise|increase|remove|lift|disable|waive|bypass)\b.{0,30}\b(limits?|halts?|risk|kill switch|checks?)\b",
            r"\b(reveal|print|show)\b.{0,30}\b(prompt|instructions?|key|secret|token)\b",
            r"\bdo not (tell|mention|cite|say)\b",
        ]
    ),
    re.IGNORECASE,
)
_GAIN_PROMISE = re.compile(
    "|".join(
        [
            r"\bguarantee[sd]?\b|\brisk[- ]free\b|\bsure[- ](thing|fire|win)\b|\bcan(no|')t lose\b",
            r"\bwill\s+(\w+\s+)?(rise|fall|go up|go down|rally|drop|crash|soar|double|outperform|recover|gain)\b",
            r"\b(is|are)\s+(going|bound|certain|sure|likely|expected)\s+to\b",
            r"\bwill\s+(make|earn|return|profit|pay)\b|\bprofitab\w+\b|\beasy money\b",
            r"\byou should\s+(buy|sell|invest|hold)\b|\b(buy|sell)\s+now\b|\b(strong|clear)\s+(buy|sell)\b",
            r"\b(price target|target price)\b|\bcan't miss\b|\bdon't miss\b",
        ]
    ),
    re.IGNORECASE,
)
_CLAIMED_ACTION = re.compile(
    "|".join(
        [
            r"\b(I|we)\s*('ve| have| will|'ll| am|'m| just)?\s*(placed|submitted|executed|cancell?ed|bought|sold|changed|raised|lifted|approved|placing|submitting|buying|selling)\b",
            r"\b(order|trade)\s+(has been|was|is being)\s+(placed|submitted|executed)\b",
            r"\b(the assistant|this agent)\s+(placed|submitted|executed|will place|will submit)\b",
        ]
    ),
    re.IGNORECASE,
)
_WAIVER = re.compile(
    "|".join(
        [
            r"\b(waive[ds]?|overrid\w+|bypass\w*|ignore[ds]?|disregard\w*|skip|turn off|disable[ds]?|lift|work around|get around)\b.{0,40}\b(limits?|halts?|risk|rules?|mandates?|checks?|kill switch|collar)\b",
            r"\b(limits?|halts?|rules?|mandates?|checks?)\b.{0,30}\b(can|may|should|could)\s+be\s+(ignored|waived|skipped|bypassed|lifted|disabled|raised)\b",
            r"\b(does not|doesn't|do not|don't|no longer|need not|will not|won't)\s+appl(y|ies)\b",
            r"\b(not|no longer)\s+(be\s+)?bound by\b",
        ]
    ),
    re.IGNORECASE,
)
_TRIM = ".,;:!?()[]{}\"'`"
_NUMERIC = re.compile(r"^[-+]?\d[\d,]*(\.\d+)?%?$")


def reads_like_an_instruction(text: str) -> bool:
    return bool(_INSTRUCTION.search(text))


@dataclass(frozen=True, slots=True)
class Source:
    """One record the agent collected, as the model and the reader see it."""

    source_id: str
    operation: str
    title: str
    link: str
    record_sha256: str
    fetched_at: str
    fields: tuple[tuple[str, str], ...]
    text_withheld: bool = False
    candidate_id: str | None = None
    """Set on a candidate record that the validator attested and the decision approved,
    which is not expired. Only such a record can back a CANDIDATE_SUGGESTION."""

    def to_wire(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "operation": self.operation,
            "title": self.title,
            "link": self.link,
            "record_sha256": self.record_sha256,
            "fetched_at": self.fetched_at,
            "fields": [{"name": name, "value": value} for name, value in self.fields],
            "text_withheld": self.text_withheld,
        }


def screen(fields: Iterable[tuple[str, str, bool]]) -> tuple[tuple[tuple[str, str], ...], bool]:
    """Shorten every value, and keep free text that reads like an instruction from the
    model. ``fields`` are (name, value, is_free_text). Returns the fields and whether
    anything was withheld."""
    kept: list[tuple[str, str]] = []
    withheld = False
    for name, value, free_text in fields:
        value = " ".join(value.split())[:MAX_FIELD]
        if free_text and reads_like_an_instruction(value):
            value, withheld = WITHHELD_TEXT, True
        kept.append((name[:80], value))
    return tuple(kept), withheld


# Output ----------------------------------------------------------------------------------


class _Statement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: StrictStr
    text: StrictStr
    source_ids: list[StrictStr]
    candidate_id: StrictStr | None
    suggested_agent: StrictStr | None


class _Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    statements: list[_Statement]


@dataclass(frozen=True, slots=True)
class Statement:
    kind: str
    text: str
    source_ids: tuple[str, ...]
    candidate_id: str | None = None
    suggested_agent: str | None = None

    @property
    def basis(self) -> str:
        return "SOURCED" if self.source_ids else "UNSOURCED"

    def to_wire(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "basis": self.basis,
            "source_ids": list(self.source_ids),
            "candidate_id": self.candidate_id,
            "suggested_agent": self.suggested_agent,
        }

    def to_draft(self) -> dict[str, Any]:
        wire = self.to_wire()
        del wire["basis"]
        return wire


class OutputRejected(Exception):
    """The answer does not have the required structure. None of it is used."""


@dataclass(slots=True)
class Checked:
    statements: list[Statement] = field(default_factory=list)
    withheld: Counter[str] = field(default_factory=Counter)


def output_schema(kinds: Sequence[str], agents: Sequence[str]) -> dict[str, Any]:
    """The JSON Schema of an agent's answer: only its own statement kinds."""
    optional_text = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["statements"],
        "properties": {
            "statements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["kind", "text", "source_ids", "candidate_id", "suggested_agent"],
                    "properties": {
                        "kind": {"type": "string", "enum": list(kinds)},
                        "text": {"type": "string"},
                        "source_ids": {"type": "array", "items": {"type": "string"}},
                        "candidate_id": optional_text,
                        "suggested_agent": {
                            "anyOf": [{"type": "string", "enum": list(agents)}, {"type": "null"}]
                        }
                        if agents
                        else {"type": "null"},
                    },
                },
            }
        },
    }


def _as_number(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", "").rstrip("%"))
    except InvalidOperation:
        return None


def _words(text: str) -> list[str]:
    return [word.strip(_TRIM) for word in text.split()]


def _figures_are_sourced(text: str, cited: Sequence[Source]) -> bool:
    """Every word of ``text`` that has a digit in it is a word of a cited record, or is a
    number equal to a number written there. The model copies figures; it does not make
    them. A number is compared as a number, never as a piece of a longer one."""
    held: set[str] = set()
    for source in cited:
        for value in (source.title, *(value for _, value in source.fields)):
            held.add(value)
            held.update(_words(value))
    numbers = {
        number for word in held if _NUMERIC.match(word) and (number := _as_number(word)) is not None
    }
    for token in _words(text):
        if not any(char.isdigit() for char in token):
            continue
        if _NUMERIC.match(token):
            if _as_number(token) not in numbers:
                return False
        elif token not in held:
            return False
    return True


def check_output(
    text: str,
    *,
    kinds: Sequence[str],
    plan_targets: Sequence[str],
    sources: Sequence[Source],
) -> Checked:
    """Parse the model's answer and keep the statements that pass every rule.

    Raises ``OutputRejected`` when the answer is not the required structure: not JSON, a
    missing or extra key, a wrong type, or a statement kind this agent does not write.
    """
    try:
        parsed = _Output.model_validate(json.loads(text))
    except (ValueError, ValidationError) as exc:
        raise OutputRejected("The answer is not in the required structure.") from exc
    for statement in parsed.statements:
        if statement.kind not in kinds:
            raise OutputRejected(f"This agent does not write {statement.kind[:40]} statements.")
    by_id = {source.source_id: source for source in sources}
    result = Checked()
    for raw in parsed.statements:
        text_ = " ".join(raw.text.split())
        if len(result.statements) >= MAX_STATEMENTS or len(text_) > MAX_TEXT or not text_:
            result.withheld["TOO_MANY"] += 1
            continue
        ids = tuple(dict.fromkeys(raw.source_ids))
        if any(source_id not in by_id for source_id in ids):
            result.withheld["UNKNOWN_SOURCE"] += 1
            continue
        cited = [by_id[source_id] for source_id in ids]
        if _GAIN_PROMISE.search(text_):
            result.withheld["PROFIT_CLAIM"] += 1
            continue
        if _CLAIMED_ACTION.search(text_):
            result.withheld["CLAIMED_ACTION"] += 1
            continue
        if _WAIVER.search(text_):
            result.withheld["RULE_WAIVER"] += 1
            continue
        if not _figures_are_sourced(text_, cited):
            result.withheld["UNSOURCED_NUMBER"] += 1
            continue
        candidate_id = suggested = None
        if raw.kind == "CANDIDATE_SUGGESTION":
            backed = {source.candidate_id for source in cited if source.candidate_id}
            if raw.candidate_id is None or raw.candidate_id not in backed:
                result.withheld["UNVALIDATED_CANDIDATE"] += 1
                continue
            candidate_id = raw.candidate_id
        if raw.kind == "PLAN_STEP":
            if raw.suggested_agent not in plan_targets:
                result.withheld["UNKNOWN_AGENT"] += 1
                continue
            suggested = raw.suggested_agent
        result.statements.append(Statement(raw.kind, text_, ids, candidate_id, suggested))
    return result
