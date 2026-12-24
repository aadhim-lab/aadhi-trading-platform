"""The replay service."""

from __future__ import annotations

from aadhi_replay.main import create_app
from aadhi_replay.pgstore import PostgresReplayStore
from aadhi_replay.ports import HttpPassportReader
from aadhi_replay.service import ReplayService

from . import Kit


async def start(kit: Kit) -> None:
    reader = HttpPassportReader(kit.client("passport"), kit.tokens("replay").token_for)
    kit.platform.apps["replay"] = create_app(
        replay=ReplayService(PostgresReplayStore(kit.db("replay")), reader),
        token_verifier=kit.verifier(),
    )
