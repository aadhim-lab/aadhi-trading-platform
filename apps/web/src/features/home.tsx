"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Freshness, MoneyText, PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, Loading } from "@/components/ui/states";
import {
  ACCOUNT_KIND,
  BOT_STATE,
  HALT_SCOPE,
  MODE,
  OPEN_ORDER_STATES,
  ORDER_STATE,
  RECONCILIATION,
  copy,
  humanize,
} from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { useBots, useHalts, useMe, useOrders, usePortfolio, useRiskEvents } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Order = Schemas["Order"];
type Bot = Schemas["Bot"];
type RiskDecision = Schemas["RiskDecision"];

export function HomeScreen() {
  const { account, isLoading, error, retry } = useAccount();

  if (isLoading) return <Loading rows={6} label="Loading your accounts" />;
  if (error) return <Failure error={error} onRetry={retry} what="your accounts" />;
  if (!account) {
    return (
      <>
        <PageHeader title={copy.home} />
        <Card>
          <Empty
            title="You have no account yet"
            action={
              <Link
                href="/accounts"
                className="inline-flex min-h-11 items-center rounded-lg bg-accent px-4 text-sm font-medium text-on-accent hover:bg-accent-hover"
              >
                Create a paper account
              </Link>
            }
          >
            A paper account trades on a simulated venue with simulated money, so you can try everything without
            risk.
          </Empty>
        </Card>
      </>
    );
  }

  const id = account.account_id;
  return (
    <>
      <PageHeader title={copy.home}>
        <span className="font-medium text-fg">{account.name}</span>
        <Badge>{ACCOUNT_KIND[account.kind]}</Badge>
        <Badge>{MODE[account.mode]} mode</Badge>
        {account.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <div className="grid gap-4 lg:grid-cols-3">
        <PortfolioCard accountId={id} />
        <TradingStatusCard />
        <OpenOrdersCard accountId={id} />
        <BotsCard accountId={id} />
        <RiskDecisionsCard accountId={id} />
      </div>
    </>
  );
}

function PortfolioCard({ accountId }: { accountId: string }) {
  const portfolio = usePortfolio(accountId);
  const data = portfolio.data;
  return (
    <Card
      title="Account value"
      className="lg:col-span-2"
      aside={
        data ? (
          <>
            {data.simulated ? <SimulatedBadge /> : null}
            <Freshness asOf={data.as_of} />
          </>
        ) : null
      }
    >
      {portfolio.isPending ? (
        <Loading rows={4} label="Loading account value" />
      ) : portfolio.isError ? (
        <Failure error={portfolio.error} onRetry={() => void portfolio.refetch()} what="the account value" />
      ) : data ? (
        <>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
            <Stat label="Equity">
              <MoneyText value={data.equity} />
            </Stat>
            <Stat label="Realised profit or loss">
              <PnlText value={data.realized_pnl} />
            </Stat>
            <Stat label="Unrealised profit or loss">
              <PnlText value={data.unrealized_pnl} />
            </Stat>
            <Stat label="Fees paid">
              <MoneyText value={data.fees_paid} />
            </Stat>
            <Stat label="Cash">
              {data.cash.length === 0 ? (
                "None"
              ) : (
                <span className="flex flex-col">
                  {data.cash.map((money) => (
                    <MoneyText key={money.currency} value={money} />
                  ))}
                </span>
              )}
            </Stat>
            <Stat label="Gross exposure">
              <MoneyText value={data.gross_exposure} />
            </Stat>
            <Stat label="Net exposure">
              <MoneyText value={data.net_exposure} />
            </Stat>
          </dl>
          <p className="mt-4 text-xs text-fg-muted">
            <Badge tone={data.reconciliation_status === "EXCEPTION" ? "warning" : "neutral"}>
              {RECONCILIATION[data.reconciliation_status]}
            </Badge>
          </p>
        </>
      ) : null}
    </Card>
  );
}

function TradingStatusCard() {
  const me = useMe();
  const halts = useHalts();
  const active = halts.data?.filter((halt) => halt.status === "ACTIVE") ?? [];
  return (
    <Card title="Trading status">
      <ul className="space-y-3 text-sm">
        <li className="flex items-start justify-between gap-3">
          <span>Emergency stop</span>
          {halts.isPending ? (
            <span className="text-fg-muted">Checking…</span>
          ) : halts.isError ? (
            <Badge tone="warning">Unknown</Badge>
          ) : active.length > 0 ? (
            <Badge tone="negative">
              Stopped: {active.map((halt) => HALT_SCOPE[halt.scope].toLowerCase()).join(", ")}
            </Badge>
          ) : (
            <Badge tone="positive">Not active</Badge>
          )}
        </li>
        <li className="flex items-start justify-between gap-3">
          <span>Live trading</span>
          <Badge tone="simulated">{me.data?.live_trading_enabled ? "On" : "Off"}</Badge>
        </li>
        {me.data?.surfaces
          .filter((surface) => surface.reason_code !== "LIVE_TRADING_DISABLED")
          .map((surface) => (
          <li key={surface.surface} className="flex items-start justify-between gap-3">
            <span>{humanize(surface.surface)}</span>
            {surface.enabled ? (
              <Badge tone="positive">Available</Badge>
            ) : (
              <Badge title={surface.reason_code}>{copy.notAvailableYet}</Badge>
            )}
          </li>
        ))}
      </ul>
      {halts.isError ? (
        <p className="mt-3 text-xs text-warning">
          The risk service did not answer, so the stop status is not known. New orders are refused while risk
          cannot answer.
        </p>
      ) : null}
    </Card>
  );
}

const ORDER_TONE: Partial<Record<Order["state"], Tone>> = {
  UNKNOWN: "warning",
  PARTIALLY_FILLED: "accent",
  WORKING: "accent",
};

const ORDER_COLUMNS: ReadonlyArray<Column<Order>> = [
  { key: "instrument", header: "Instrument", primary: true, cell: (order) => <InstrumentName id={order.intent.instrument_id} /> },
  { key: "side", header: "Side", cell: (order) => (order.intent.side === "BUY" ? "Buy" : "Sell") },
  { key: "quantity", header: "Quantity", numeric: true, cell: (order) => formatQuantity(order.intent.quantity) },
  { key: "filled", header: "Filled", numeric: true, cell: (order) => formatQuantity(order.filled_quantity) },
  {
    key: "state",
    header: "Status",
    cell: (order) => <Badge tone={ORDER_TONE[order.state] ?? "neutral"}>{ORDER_STATE[order.state]}</Badge>,
  },
  { key: "updated", header: "Updated", cell: (order) => <span className="num">{formatDateTime(order.updated_at)}</span> },
];

function OpenOrdersCard({ accountId }: { accountId: string }) {
  const orders = useOrders(accountId);
  const open = orders.data?.filter((order) => OPEN_ORDER_STATES.has(order.state)) ?? [];
  return (
    <Card
      title="Open orders"
      className="lg:col-span-2"
      flush
      aside={orders.data ? <span className="num">{open.length} open</span> : null}
    >
      {orders.isPending ? (
        <Loading label="Loading orders" />
      ) : orders.isError ? (
        <Failure error={orders.error} onRetry={() => void orders.refetch()} what="orders" />
      ) : open.length === 0 ? (
        <Empty title="No open orders">Orders that are working or waiting appear here.</Empty>
      ) : (
        <DataList caption="Open orders" columns={ORDER_COLUMNS} rows={open} rowKey={(order) => order.order_id} />
      )}
    </Card>
  );
}

const BOT_TONE: Record<Bot["state"], Tone> = {
  RUNNING: "positive",
  STARTING: "accent",
  PAUSED: "warning",
  HALTED: "negative",
  ERROR: "negative",
  STOPPED: "neutral",
};

function BotsCard({ accountId }: { accountId: string }) {
  const bots = useBots(accountId);
  return (
    <Card title="Bots" aside={<span>Bots run on the server and keep running when you close this page</span>}>
      {bots.isPending ? (
        <Loading label="Loading bots" />
      ) : bots.isError ? (
        <Failure error={bots.error} onRetry={() => void bots.refetch()} what="bots" />
      ) : bots.data.length === 0 ? (
        <Empty title="No bots on this account" />
      ) : (
        <ul className="divide-y divide-line">
          {bots.data.map((bot) => (
            <li key={bot.bot_id} className="flex items-center justify-between gap-3 py-2 text-sm first:pt-0 last:pb-0">
              <span className="min-w-0">
                <span className="block truncate font-medium">{bot.name}</span>
                <span className="text-xs text-fg-muted">
                  {humanize(bot.kind)}
                  {bot.state_reason ? ` · ${bot.state_reason}` : ""}
                </span>
              </span>
              <Badge tone={BOT_TONE[bot.state]}>{BOT_STATE[bot.state]}</Badge>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function RiskDecisionsCard({ accountId }: { accountId: string }) {
  const events = useRiskEvents(accountId);
  return (
    <Card title="Recent risk decisions" className="lg:col-span-3" flush>
      {events.isPending ? (
        <Loading label="Loading risk decisions" />
      ) : events.isError ? (
        <Failure error={events.error} onRetry={() => void events.refetch()} what="risk decisions" />
      ) : events.data.length === 0 ? (
        <Empty title="No risk decisions yet">
          Every order is checked by the independent risk service first. Approvals and rejections both appear here.
        </Empty>
      ) : (
        <DataList
          caption="Recent risk decisions"
          columns={RISK_COLUMNS}
          rows={events.data}
          rowKey={(decision) => decision.risk_decision_id}
        />
      )}
    </Card>
  );
}

export const RISK_COLUMNS: ReadonlyArray<Column<RiskDecision>> = [
  {
    key: "outcome",
    header: "Decision",
    primary: true,
    cell: (decision) => (
      <Badge tone={decision.outcome === "APPROVED" ? "positive" : "negative"}>
        {decision.outcome === "APPROVED" ? "Approved" : "Rejected"}
      </Badge>
    ),
  },
  {
    key: "reasons",
    header: "Reasons",
    cell: (decision) => decision.reason_codes.map(humanize).join(", ") || "None given",
  },
  {
    key: "failed",
    header: "Checks failed",
    cell: (decision) =>
      decision.checks
        .filter((check) => !check.passed)
        .map((check) => humanize(check.check))
        .join(", ") || "None",
  },
  { key: "policy", header: "Policy version", numeric: true, cell: (decision) => decision.policy_version },
  { key: "when", header: "Decided", cell: (decision) => <span className="num">{formatDateTime(decision.decided_at)}</span> },
];
