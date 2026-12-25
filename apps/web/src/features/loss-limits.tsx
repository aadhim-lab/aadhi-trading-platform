"use client";

import type { Schemas } from "@aadhi/contracts";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Card, Stat } from "@/components/ui/card";
import { Freshness, MoneyText, PnlText } from "@/components/ui/money";
import { Failure, Loading } from "@/components/ui/states";
import { LOSS_STATE, LOSS_UNKNOWN } from "@/lib/copy";
import { formatDateTime, formatPercent } from "@/lib/format";
import { useRiskPauses, useRiskStatus } from "@/lib/queries";

const TONE: Record<Schemas["RiskStatus"]["state"], Tone> = { OK: "positive", NEAR_LIMIT: "warning", REACHED: "negative", UNKNOWN: "warning" };

/** Today's loss and the fall from the peak against the limits, as the risk service counts them. */
export function LossLimitsCard({ accountId, className }: { accountId: string; className?: string }) {
  const status = useRiskStatus(accountId);
  const pauses = useRiskPauses(accountId).data;
  const data = status.data;
  // No limits are set. The page already says so, and there is nothing to measure against.
  if (data === null) return null;
  return (
    <Card
      title="Loss limits"
      {...(className ? { className } : {})}
      aside={
        data ? (
          <>
            {data.simulated ? <SimulatedBadge /> : null}
            <Freshness asOf={data.as_of} />
          </>
        ) : null
      }
    >
      {status.isPending ? (
        <Loading rows={2} label="Loading the loss limits" />
      ) : status.isError ? (
        <Failure error={status.error} onRetry={() => void status.refetch()} what="the loss limits" />
      ) : data ? (
        <>
          <p className="mb-4 flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={TONE[data.state]}>{LOSS_STATE[data.state].label}</Badge>
            <span>{LOSS_STATE[data.state].meaning}</span>
          </p>
          {data.unknown_reason ? <p className="mb-4 text-sm text-warning">{LOSS_UNKNOWN[data.unknown_reason]}</p> : null}
          {pauses?.paused_until ? (
            <p className="mb-4 text-sm font-medium">
              Paused after {pauses.losing_streak} losing trades in a row. New positions are refused until {formatDateTime(pauses.paused_until)}.
            </p>
          ) : null}
          <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Today's loss" hint={<>Limit <MoneyText value={data.max_daily_loss} /></>}>
              {data.daily_loss ? <MoneyText value={data.daily_loss} /> : "Not known"}
            </Stat>
            <Stat label="Today's result" hint={`Since ${formatDateTime(data.day_start)}`}>
              {data.day_pnl ? <PnlText value={data.day_pnl} /> : "Not known"}
            </Stat>
            <Stat label="Fall from the highest value" hint={`Limit ${formatPercent(data.max_drawdown_pct)}`}>
              {data.drawdown_pct ? formatPercent(data.drawdown_pct) : "Not known"}
            </Stat>
            <Stat label="Losing trades in a row" hint={pauses ? `Pauses at ${pauses.max_losing_streak}` : undefined}>
              {pauses ? pauses.losing_streak : "Not known"}
            </Stat>
          </dl>
        </>
      ) : null}
    </Card>
  );
}
