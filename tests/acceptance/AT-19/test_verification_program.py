"""AT-19.15: the verification program, run by itself, and who may still get a record."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from aadhi_contracts import models

pytestmark = [
    pytest.mark.at("AT-19"),
    pytest.mark.scenario("AT-19.15"),
    pytest.mark.req("V3-27.06"),
]


def check(folder: Path, manifest: Any, keys: Any) -> tuple[int, dict[str, Any]]:
    """What the program says about a manifest, and how it ends. It gets two files and no
    setting of the platform."""
    (folder / "manifest.json").write_text(json.dumps(manifest))
    (folder / "keys.json").write_text(json.dumps(keys))
    done = subprocess.run(
        [sys.executable, "-m", "aadhi_passport.verifier", "manifest.json", "keys.json"],
        cwd=folder, capture_output=True, text=True, timeout=60, check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith("AADHI_")},
    )  # fmt: skip
    assert done.stdout, done.stderr
    return done.returncode, json.loads(done.stdout)


async def test_the_program_names_what_is_wrong_and_access_ends_when_it_is_taken_away(
    platform: Any, organisation: Any, tmp_path: Path
) -> None:
    """A record of an order is exported and checked by the verification program, which gets the file and the public keys only. It passes. With a changed, a missing or a moved event, with a key that is not in the history or was withdrawn, it fails and gives a status, a reason and the place, and the platform's own check says the same. A colleague who may see the account gets the files; once the account is taken from them they get neither the files nor a new export."""
    p, ws, who = platform, organisation, organisation.manager
    order = await p.call("submitOrder", who, json=await ws.order())
    decision = order["intent"]["decision_id"]
    made = await p.call(
        "createPassportExport", who, decision_id=decision,
        json={"formats": ["JSON_MANIFEST", "CSV", "PDF"]},
    )  # fmt: skip
    file = {"export_id": made["export_id"], "export_format": "JSON_MANIFEST"}
    manifest = await p.call("downloadPassportExportFile", who, **file)
    keys = await p.call("listPassportKeys", None)
    assert all(key["valid_from"] and key["status"] for key in keys["items"])
    assert not any("private" in name for key in keys["items"] for name in key)

    code, verdict = check(tmp_path, manifest, keys)
    assert (code, verdict["valid"], verdict["status"]) == (0, True, "VALID")
    assert verdict["checked_events"] == len(manifest["events"]) >= 3

    def altered(change: Any) -> Any:
        copied = copy.deepcopy(manifest)
        change(copied["events"])
        return copied

    faults = {
        "TAMPERED": altered(lambda events: events[1]["payload"].update(outcome="REJECTED")),
        "EVENT_MISSING": altered(lambda events: events.pop(1)),
        "REORDERED": altered(lambda events: events.insert(1, events.pop(2))),
    }
    for status, changed in faults.items():
        code, verdict = check(tmp_path, changed, keys)
        assert (code, verdict["valid"], verdict["status"]) == (1, False, status)
        assert verdict["detail"] and verdict["first_failed_sequence"] == 1
        assert await p.call("verifyPassportManifest", who, json=changed) == verdict

    used = manifest["signing_key_id"]
    others = {"items": [k for k in keys["items"] if k["key_id"] != used]}
    withdrawn = {
        "items": [{**k, "status": "REVOKED"} if k["key_id"] == used else k for k in keys["items"]]
    }
    for status, history in (("UNKNOWN_KEY", others), ("REVOKED_KEY", withdrawn)):
        code, verdict = check(tmp_path, manifest, history)
        assert (code, verdict["valid"], verdict["status"]) == (1, False, status)
        assert used in verdict["detail"]

    colleague = await p.member(ws.admin, models.Role.PORTFOLIO_MANAGER, accounts=(ws.account,))
    assert await p.call("downloadPassportExportFile", colleague, **file) == manifest
    await p.step_up(ws.admin)
    await p.call(
        "replaceMemberAccounts", ws.admin, user_id=colleague.user_id, json={"account_ids": []}
    )
    await p.sign_in(colleague)
    for kind in ("JSON_MANIFEST", "CSV", "PDF"):
        answer = await p.ask(
            "downloadPassportExportFile", colleague, **{**file, "export_format": kind}
        )
        assert answer.status_code in {403, 404}, kind
    answer = await p.ask(
        "createPassportExport", colleague, decision_id=decision, json={"formats": ["CSV"]},
    )  # fmt: skip
    assert answer.status_code in {403, 404}
    assert await p.call("downloadPassportExportFile", who, **file) == manifest
