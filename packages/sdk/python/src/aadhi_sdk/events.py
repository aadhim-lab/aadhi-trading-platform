"""Building and reading event envelopes.

Every event on the bus is an ``EventEnvelope`` whose payload matches the schema registered
for its topic. ``new_event`` refuses a payload of the wrong type, a private event without a
tenant, and a result-carrying payload that is not marked simulated.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aadhi_contracts import models, topics
from aadhi_contracts.base import ContractModel

from aadhi_sdk.ids import new_id

__all__ = ["new_event", "parse_event", "payload_of"]


def _topic(name: str) -> topics.Topic:
    try:
        return topics.TOPICS[name]
    except KeyError:
        raise ValueError(f"unknown event type {name!r}; register it in the contract") from None


def new_event(
    topic: topics.Topic | str,
    payload: ContractModel,
    *,
    producer: str,
    correlation_id: str,
    sequence: int,
    tenant_id: str | None = None,
    causation_id: str | None = None,
    event_time: datetime | None = None,
    simulated: bool | None = None,
) -> models.EventEnvelope:
    """Wrap ``payload`` in a validated envelope for ``topic``."""
    meta = _topic(topic) if isinstance(topic, str) else topic
    if not isinstance(payload, meta.payload):
        raise TypeError(
            f"{meta.name} carries {meta.payload.__name__}, not {type(payload).__name__}"
        )
    if producer != meta.owner:
        raise PermissionError(f"{meta.name} is produced by {meta.owner}, not {producer}")
    if meta.tenant_scoped and not tenant_id:
        raise ValueError(f"{meta.name} is a private event and needs a tenant_id")
    wire = payload.to_wire()
    payload_simulated = wire.get("simulated")
    if simulated is None:
        # Nothing in this build is live, so the safe default is "simulated".
        simulated = True if payload_simulated is None else bool(payload_simulated)
    if payload_simulated is not None and bool(payload_simulated) != simulated:
        raise ValueError("envelope and payload disagree on 'simulated'")
    key = wire.get(meta.partition_key)
    if key is None:
        raise ValueError(f"payload has no value for partition key {meta.partition_key!r}")
    now = datetime.now(UTC)
    return models.EventEnvelope(
        event_id=new_id("event"),
        event_type=meta.name,
        schema_version=meta.schema_version,
        tenant_id=tenant_id,
        correlation_id=correlation_id,
        causation_id=causation_id,
        producer=producer,
        event_time=event_time or now,
        ingest_time=now,
        partition_key=str(key),
        sequence=sequence,
        classification=models.DataClassification(meta.classification),
        simulated=simulated,
        payload=wire,
    )


def parse_event(raw: dict[str, Any] | str | bytes) -> tuple[models.EventEnvelope, ContractModel]:
    """Validate an incoming envelope and its payload. Unknown topics are refused."""
    if isinstance(raw, str | bytes):
        envelope = models.EventEnvelope.model_validate_json(raw)
    else:
        envelope = models.EventEnvelope.model_validate(raw)
    meta = _topic(envelope.event_type)
    if envelope.schema_version != meta.schema_version:
        raise ValueError(f"{meta.name}: schema version {envelope.schema_version} is not supported")
    if meta.tenant_scoped and not envelope.tenant_id:
        raise ValueError(f"{meta.name} is a private event and has no tenant_id")
    # What ``new_event`` makes sure of when an event is written, is true when one is read.
    if envelope.producer != meta.owner:
        raise ValueError(f"{meta.name} is produced by {meta.owner}, not {envelope.producer}")
    if envelope.payload.get("simulated", envelope.simulated) != envelope.simulated:
        raise ValueError(f"{meta.name}: envelope and payload disagree on 'simulated'")
    if str(envelope.payload.get(meta.partition_key)) != envelope.partition_key:
        raise ValueError(f"{meta.name}: envelope and payload disagree on {meta.partition_key!r}")
    return envelope, meta.payload.model_validate(envelope.payload)


def payload_of(envelope: models.EventEnvelope) -> ContractModel:
    return _topic(envelope.event_type).payload.model_validate(envelope.payload)
