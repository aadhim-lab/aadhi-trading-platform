"""An outside program is let in, sends a signed signal, gets a new key and is shut out."""

from __future__ import annotations

from aadhi_sdk import signals
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .._outside import Sender, TradingView
from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    sender = await Sender.registered(ws)
    source = sender.source["source_id"]
    receipt = await sender.send()
    assert receipt["status"] == "ACCEPTED_AS_CANDIDATE", receipt
    ws.own(source, receipt["signal_id"], receipt["candidate_id"], receipt["decision_id"])
    await p.call("getSignal", who, signal_id=receipt["signal_id"])
    listed = await p.call("listSignals", who, params={"source_id": source})
    assert [s["signal_id"] for s in listed["items"]] == [receipt["signal_id"]]
    public_key = signals.public_key_text(Ed25519PrivateKey.generate())
    await p.call("addSignalKey", who, source_id=source, json={"public_key": public_key})
    # One is revoked, and one stays in force for what comes after.
    spare = await Sender.registered(ws)
    ws.own(spare.source["source_id"])
    ws.twins[spare.source["source_id"]] = source
    await p.call("revokeSignalSource", who, source_id=spare.source["source_id"])
    # TradingView, which cannot sign, sends an alert to its secret address.
    body = TradingView.registration(sender)
    issued = await p.call("createTradingViewSource", who, json=body)
    charts = TradingView(sender, issued)
    answer = await p.call(
        "ingestTradingViewAlert", None, params={"token": charts.token}, json=charts.alert()
    )
    assert answer["status"] == "ACCEPTED_AS_CANDIDATE", answer
    ws.own(
        charts.source["source_id"],
        answer["signal_id"],
        answer["candidate_id"],
        answer["decision_id"],
    )
    await p.call("listSignalSources", who)


WALK = Walk(order=66, run=walk, everyone={"listSignalSources"})
