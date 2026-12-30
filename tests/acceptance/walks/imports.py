"""A person's own statements: imports, corporate actions, books and reports."""

from __future__ import annotations

import hashlib
import json

from .._platform import Workspace, tradebook
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    done = await p.call(
        "registerInstruments", who,
        json={"items": [{"venue": "NSE", "symbol": "DMART", "isin": "INE192R01011"}]},
    )  # fmt: skip
    assert done["items"][0]["instrument"]["provisional"] is True, "not on the common list"
    own = done["items"][0]["instrument"]["instrument_id"]
    ws.own(own, account=False)
    await p.call("getInstrument", who, instrument_id=own)
    # What the statement says happened to that security. One is kept, one removed.
    for ex_date in ("2020-03-02", "2021-03-01"):
        action = await p.call(
            "recordCorporateAction", who,
            json={"instrument_id": own, "type": "SPLIT", "ex_date": ex_date,
                  "ratio_new": 2, "ratio_old": 1},
        )  # fmt: skip
        ws.own(action["corporate_action_id"], account=False)
    await p.call("removeCorporateAction", who, corporate_action_id=action["corporate_action_id"])
    await p.call("listCorporateActions", who, params={"instrument_id": own})
    jobs = []
    for quantity in (10, 20):
        job = await p.call(
            "createImport", who, file=tradebook(quantity),
            data={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
        )  # fmt: skip
        jobs.append(job["import_id"])
    ws.twins[jobs[0]] = jobs[1]
    ws.own(*jobs)
    other = tradebook(5)
    read = await p.call("readImportColumns", who, file=other, data={"source": "GENERIC_CSV"})
    mapping = {
        "broker": "Example Securities",
        "header_row": read["header_row"],
        "columns": read["suggested"],
    }
    job = await p.call(
        "createImport", who, file=other,
        data={"account_id": ws.imported, "source": "GENERIC_CSV", "mapping": json.dumps(mapping)},
    )  # fmt: skip
    ws.own(job["import_id"])
    third = tradebook(30)
    announced = await p.call(
        "createUploadSession", who,
        json={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV",
              "file_sha256": hashlib.sha256(third).hexdigest(), "file_bytes": len(third)},
    )  # fmt: skip
    job = await p.call(
        "createImport", who, file=third,
        data={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV",
              "upload_token": announced["upload_token"]},
    )  # fmt: skip
    ws.own(job["import_id"])
    await p.call("getImport", who, import_id=jobs[0])
    await p.call("confirmImport", who, import_id=jobs[0])
    await p.deliver()

    control = await p.service("control", ws.tenant_id)
    opened = next(
        body for _, body in p.deliveries["ledger"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
        and body["events"][0]["event_type"] == "account.opened/v1"
    )  # fmt: skip
    again = await p.call("applyLedgerEvents", control, json=opened)
    assert again["duplicates"] == 1 and again["applied"] == 0
    for account in (ws.account, ws.imported):
        for name in (
            "getPortfolio", "listPositions", "listLedgerEntries", "listOrderReconciliations",
            "listSettlements",
        ):  # fmt: skip
            await p.call(name, who, account_id=account)
    await p.call("getTradeCheckup", who, account_id=ws.imported)
    finding = await p.call(
        "reconcileVenueStatement", who, account_id=ws.imported,
        json={
            "venue": "SAMPLE", "origin": "USER_PROVIDED",
            "period_start": "2020-01-01T00:00:00Z", "period_end": "2020-01-02T00:00:00Z",
            "trades": [],
        },
    )  # fmt: skip
    ws.own(finding["statement_reconciliation_id"])
    await p.call("listStatementReconciliations", who, account_id=ws.imported)
    await p.call("listExternalActivity", who, account_id=ws.imported)
    kept = await p.call(
        "recordFxRate", who, account_id=ws.imported,
        json={
            "from_currency": "USDT", "rate": "83", "as_of": "2020-01-01T00:00:00Z",
            "origin": "SIMULATED",
        },
    )  # fmt: skip
    ws.own(kept["fx_rate_id"])
    await p.call("listFxRates", who, account_id=ws.imported)
    # What an idea for this account is costed in, which only research asks.
    settles = await p.call(
        "getSettlementCurrency", await p.service("research", ws.tenant_id),
        account_id=ws.imported, params={"currency": "USDT"},
    )  # fmt: skip
    assert settles["base_currency"] == "INR" and settles["rate"]["fx_rate_id"] == kept["fx_rate_id"]
    # What the check of loss limits asks, for several accounts at once.
    worth = await p.call(
        "listAccountPortfolios", await p.service("risk", ws.tenant_id),
        params={"account_ids": f"{ws.imported},{ws.account}"},
    )  # fmt: skip
    assert [w["account_id"] for w in worth["items"]] == [ws.imported, ws.account]
    await p.call(
        "getStatementReconciliation", who, account_id=ws.imported,
        statement_reconciliation_id=finding["statement_reconciliation_id"],
    )  # fmt: skip
    report = await p.call(
        "createReport", who,
        json={"kind": "LEDGER", "format": "JSON", "account_id": ws.imported},
    )  # fmt: skip
    ws.own(report["report_id"])
    await p.call("listReports", who)
    await p.call("getReport", who, report_id=report["report_id"])
    await p.call("downloadReport", who, report_id=report["report_id"])
    note = await p.call(
        "createJournalNote", who,
        json={"account_id": ws.imported, "text": "Why I took this trade.", "tags": ["plan"]},
    )  # fmt: skip
    ws.own(note["note_id"])
    current = {"If-Match": '"1"'}
    await p.call("listJournalNotes", who, params={"account_id": ws.imported})
    await p.call("getJournalNote", who, note_id=note["note_id"])
    await p.call(
        "updateJournalNote", who, note_id=note["note_id"], headers=current,
        json={"tags": ["plan", "review"]},
    )  # fmt: skip
    spare = await p.call(
        "createJournalNote", who, json={"account_id": ws.imported, "text": "A slip."}
    )
    ws.own(spare["note_id"])
    await p.call("deleteJournalNote", who, note_id=spare["note_id"], headers=current)


WALK = Walk(
    order=40,
    run=walk,
    # Corporate actions recorded from a statement belong to the workspace.
    stateless={"readImportColumns"},
    everyone={
        "readImportColumns",
        "registerInstruments",
        "listReports",
        "listCorporateActions",
        "recordCorporateAction",
    },
    keeps_own_copy={"applyLedgerEvents"},
    carries_tenant={"applyLedgerEvents"},
    empty_for_services={
        "getPortfolio",
        "listAccountPortfolios",
        "listPositions",
        "listLedgerEntries",
        "listOrderReconciliations",
        "listSettlements",
        "listStatementReconciliations",
        "listExternalActivity",
        "listFxRates",
    },
)
