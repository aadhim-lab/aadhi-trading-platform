"""The Passport: the signed record of every decision."""

from __future__ import annotations

from typing import Any

from aadhi_passport import keys
from aadhi_passport.audit import ControlAudit
from aadhi_passport.keyhistory import reconcile
from aadhi_passport.main import create_app
from aadhi_passport.pgstore import PostgresPassportStore

from . import Kit


async def start(kit: Kit) -> None:
    p, evidence = kit.platform, PostgresPassportStore(kit.db("passport"))

    audit = ControlAudit(kit.tokens("passport"), kit.client("control"))

    async def start_passport(key_file: dict[str, Any]) -> None:
        signing_key, ring = keys.parse_key_file(key_file)
        await reconcile(evidence.database, ring, clock=p.market_clock)
        p.passport_keys = key_file
        p.apps["passport"] = create_app(
            store=evidence, signing_key=signing_key, keys=ring, token_verifier=kit.verifier(),
            clock=p.market_clock, audit=audit,
        )  # fmt: skip

    p.restart_passport = start_passport
    await p.restart_passport(keys.new_key_file())
