"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { MoneyText } from "@/components/ui/money";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { MANDATE_STATUS } from "@/lib/copy";
import { formatDateTime, formatQuantity, shorten } from "@/lib/format";
import { useDecideMandate, useMandates, useMe } from "@/lib/queries";
import { canSetLimits } from "@/lib/roles";
import { InstrumentName } from "./instrument-name";

type Mandate = Schemas["Mandate"];
type Action = "approve" | "revoke";

const TONE: Record<Mandate["status"], Tone> = {
  PROPOSED: "warning",
  APPROVED: "positive",
  REVOKED: "neutral",
  EXPIRED: "neutral",
};

/** Permissions that let a bot act on the account, inside fixed bounds and until a date. */
export function MandatesCard({ accountId, name }: { accountId: string; name: string }) {
  const mandates = useMandates(accountId);
  const me = useMe().data;
  const [deciding, setDeciding] = useState<{ mandate: Mandate; action: Action } | null>(null);

  // The risk service decides. A personal trader approves their own; an organisation needs a
  // second person with authority.
  const roles = me?.membership.roles ?? [];
  const mayApprove = (mandate: Mandate) =>
    roles.includes("RETAIL_TRADER") || (canSetLimits(roles) && mandate.proposed_by !== me?.user.user_id);

  const columns: ReadonlyArray<Column<Mandate>> = [
    {
      key: "status",
      header: "Mandate",
      primary: true,
      cell: (mandate) => (
        <span className="flex flex-wrap items-center gap-2">
          <span className="num" title={mandate.mandate_id}>
            {shorten(mandate.mandate_id)}
          </span>
          <Badge tone={TONE[mandate.status]}>{MANDATE_STATUS[mandate.status]}</Badge>
        </span>
      ),
    },
    { key: "capital", header: "Capital", numeric: true, cell: (mandate) => <MoneyText value={mandate.terms.max_capital} /> },
    { key: "loss", header: "Largest loss", numeric: true, cell: (mandate) => <MoneyText value={mandate.terms.max_loss} /> },
    { key: "until", header: "Until", cell: (mandate) => <span className="num">{formatDateTime(mandate.terms.expires_at)}</span> },
    {
      key: "actions",
      header: "",
      cell: (mandate) => (
        <span className="flex flex-wrap gap-2">
          {mandate.status === "PROPOSED" && mayApprove(mandate) ? (
            <Button size="sm" onClick={() => setDeciding({ mandate, action: "approve" })}>
              Review
            </Button>
          ) : null}
          {mandate.status === "PROPOSED" || mandate.status === "APPROVED" ? (
            <Button size="sm" variant="ghost" onClick={() => setDeciding({ mandate, action: "revoke" })}>
              Withdraw
            </Button>
          ) : null}
        </span>
      ),
    },
  ];

  return (
    <Card title={`Bot permissions for ${name}`} flush>
      {mandates.isPending ? (
        <Loading label="Loading bot permissions" />
      ) : mandates.isError ? (
        <Failure error={mandates.error} onRetry={() => void mandates.refetch()} what="bot permissions" />
      ) : mandates.data.length === 0 ? (
        <Empty title="No bot may trade this account">
          A bot needs an approved mandate with a capital limit, a loss limit and an end date.
        </Empty>
      ) : (
        <DataList caption="Bot permissions" columns={columns} rows={mandates.data} rowKey={(mandate) => mandate.mandate_id} />
      )}
      <Dialog
        open={deciding !== null}
        onClose={() => setDeciding(null)}
        title={deciding?.action === "approve" ? "Approve this mandate" : "Withdraw this mandate"}
      >
        {deciding ? <DecideForm {...deciding} onDone={() => setDeciding(null)} /> : null}
      </Dialog>
    </Card>
  );
}

function DecideForm({ mandate, action, onDone }: { mandate: Mandate; action: Action; onDone: () => void }) {
  const decide = useDecideMandate();
  const { keyFor } = useIdempotencyKey();
  const { terms } = mandate;
  const approve = action === "approve";
  return (
    <div className="space-y-4">
      <p className="text-sm text-fg-muted">
        {approve
          ? "The bot may place simulated orders on this account inside these bounds, without asking each time. You can withdraw it at any moment."
          : "The bot can place no more orders under this mandate, not even to sell what it holds. This cannot be undone; a new mandate would have to be approved."}
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
        <dt className="text-fg-muted">Capital</dt>
        <dd className="text-right">
          <MoneyText value={terms.max_capital} />
        </dd>
        <dt className="text-fg-muted">Largest loss</dt>
        <dd className="text-right">
          <MoneyText value={terms.max_loss} />
        </dd>
        {terms.max_leverage ? (
          <>
            <dt className="text-fg-muted">Largest leverage</dt>
            <dd className="num text-right">{formatQuantity(terms.max_leverage)}</dd>
          </>
        ) : null}
        <dt className="text-fg-muted">Instruments</dt>
        <dd className="flex flex-col items-end">
          {terms.instrument_ids.map((id) => (
            <InstrumentName key={id} id={id} />
          ))}
        </dd>
        <dt className="text-fg-muted">Strategies</dt>
        <dd className="num flex flex-col items-end">
          {terms.strategy_version_ids.map((id) => (
            <span key={id} title={id}>
              {shorten(id)}
            </span>
          ))}
        </dd>
        {terms.time_windows?.length ? (
          <>
            <dt className="text-fg-muted">Only during</dt>
            <dd className="num text-right">{terms.time_windows.join(", ")}</dd>
          </>
        ) : null}
        <dt className="text-fg-muted">Until</dt>
        <dd className="num text-right">{formatDateTime(terms.expires_at)}</dd>
      </dl>
      <FormError error={decide.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>{approve ? "Not now" : "Keep it"}</Button>
        <Button
          variant={approve ? "primary" : "danger"}
          busy={decide.isPending}
          onClick={() =>
            decide.mutate(
              { mandateId: mandate.mandate_id, action, key: keyFor({ action, mandate: mandate.mandate_id }) },
              { onSuccess: onDone },
            )
          }
        >
          {approve ? "Approve mandate" : "Withdraw mandate"}
        </Button>
      </div>
    </div>
  );
}
