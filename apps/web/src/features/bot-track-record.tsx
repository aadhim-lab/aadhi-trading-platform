"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { PnlText } from "@/components/ui/money";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { BOT_STATE } from "@/lib/copy";
import { formatDateTime, formatDay, formatPercent } from "@/lib/format";
import { useBotTrackRecord } from "@/lib/queries";

type Track = Schemas["BotTrack"];

const VERDICT: Record<Track["verdict"], { label: string; tone: Tone }> = {
  NOT_KNOWN: { label: "Not known", tone: "neutral" },
  TOO_EARLY: { label: "Too early to say", tone: "neutral" },
  NO_GAIN: { label: "No gain", tone: "negative" },
  BEHIND_HOLDING: { label: "Behind holding", tone: "warning" },
  COULD_BE_LUCK: { label: "Could be luck", tone: "warning" },
  GENERATED_PRICES: { label: "Made-up prices", tone: "neutral" },
  EARNED_SO_FAR: { label: "Earned so far", tone: "positive" },
};

function Result({ amount, pct }: { amount: Schemas["Money"] | null | undefined; pct: string | null | undefined }) {
  if (!amount || pct == null) return <>Not known</>;
  return (
    <span className="whitespace-nowrap">
      <PnlText value={amount} />
      <span className="block text-xs text-fg-muted">{formatPercent(pct)}</span>
    </span>
  );
}

const COLUMNS: ReadonlyArray<Column<Track>> = [
  {
    key: "name",
    header: "Bot",
    primary: true,
    cell: (row) => (
      <span>
        <Link href={`/bots/${row.bot_id}`} className="font-semibold text-accent-text hover:underline">
          {row.name}
        </Link>
        <span className="block text-xs font-normal text-fg-muted">
          {BOT_STATE[row.state]}, since {formatDay(row.started_at.slice(0, 10))}
          {row.ended_at ? ` until ${formatDay(row.ended_at.slice(0, 10))}` : ""}
          {row.real_prices === false ? ", made-up prices" : ""}
        </span>
      </span>
    ),
  },
  { key: "result", header: "Result after costs", numeric: true, cell: (row) => <Result amount={row.result} pct={row.result_pct} /> },
  { key: "holding", header: "Just holding", numeric: true, cell: (row) => <Result amount={row.holding_result} pct={row.holding_result_pct} /> },
  { key: "against", header: "Against holding", numeric: true, cell: (row) => (row.against_holding ? <PnlText value={row.against_holding} className="whitespace-nowrap" /> : "Not known") },
  { key: "fall", header: "Worst fall", numeric: true, cell: (row) => (row.worst_fall_pct == null ? "Not known" : formatPercent(row.worst_fall_pct)) },
  { key: "trades", header: "Trades", numeric: true, cell: (row) => row.trades },
  { key: "days", header: "Days measured", numeric: true, cell: (row) => row.days_measured },
  {
    key: "verdict",
    header: "Verdict",
    cell: (row) => (
      <span className="inline-block max-w-64">
        <Badge tone={VERDICT[row.verdict].tone}>{VERDICT[row.verdict].label}</Badge>
        <span className="mt-1 block text-xs text-fg-muted">{row.reason}</span>
      </span>
    ),
  },
];

/** What every bot really brought, the losing ones too. Nothing at all for a workspace that may not see it. */
export function BotTrackRecordCard({ accountId }: { accountId: string | null }) {
  const record = useBotTrackRecord(accountId);
  const data = record.data;
  if (!data?.available) return null;
  const known = data.items.filter((row) => row.result);
  const ahead = known.filter((row) => !/^(-|0(\.0+)?$)/.test(row.result!.amount)).length;
  const beat = data.items.filter((row) => row.against_holding && !/^(-|0(\.0+)?$)/.test(row.against_holding.amount)).length;
  const measured = data.items.map((row) => row.as_of ?? "").sort().at(-1);
  return (
    <Card
      title="Track record"
      aside={
        <span className="flex flex-wrap gap-2">
          <Badge>Only you see this</Badge>
          {data.simulated ? <SimulatedBadge /> : null}
        </span>
      }
      className="mt-4"
    >
      {data.items.length === 0 ? (
        <p className="text-sm text-fg-muted">No bot on this account was started yet. The record of a bot begins when you start it.</p>
      ) : (
        <>
          <p className="mb-3 text-sm">
            {known.length === 0
              ? "No bot was measured yet."
              : `${ahead} of ${known.length} ${known.length === 1 ? "bot is" : "bots are"} ahead of cash, ${beat} ahead of just holding.`}
            {measured ? <span className="text-fg-muted"> Last measured {formatDateTime(measured)}.</span> : null}
          </p>
          <div className="-mx-4">
            <DataList caption="Track record of the bots" columns={COLUMNS} rows={data.items} rowKey={(row) => row.bot_id} />
          </div>
        </>
      )}
      {data.never_started > 0 ? <p className="mt-3 text-sm text-fg-muted">Never started, so not listed: {data.never_started}.</p> : null}
      <p className="mt-3 text-sm text-fg-muted">{data.pass_mark.text}</p>
      <p className="mt-2 text-sm text-fg-muted">{data.statement}</p>
      <SharingNotice text={data.sharing_notice} className="mt-2" />
    </Card>
  );
}
