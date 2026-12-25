"use client";

import type { Schemas } from "@aadhi/contracts";
import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { Route } from "next";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Freshness } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, Loading } from "@/components/ui/states";
import {
  ACCOUNT_KIND,
  BOT_STATE,
  HALT_SCOPE,
  MODE,
  OPEN_ORDER_STATES,
  ORDER_STATE,
  STRATEGY_KIND,
  copy,
  humanize,
  reasonText,
  riskCheckText,
} from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { PRICED_VENUE, useBots, useHalts, useInstruments, useMe, useOrders, usePortfolio, useQuotes, useRiskEvents, useRiskPolicy, useRiskStatus } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { LossLimitsCard } from "./loss-limits";
import { PortfolioSummary } from "./portfolio-summary";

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
            risk. New here? Read the{" "}
            <Link href="/guide" className="font-medium text-accent-text hover:underline">
              user guide
            </Link>{" "}
            first.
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
      <AttentionCard account={account} />
      <div className="grid gap-4 lg:grid-cols-3">
        <PortfolioCard accountId={id} />
        <TradingStatusCard />
        <LossLimitsCard accountId={id} className="lg:col-span-3" />
        <OpenOrdersCard accountId={id} />
        <BotsCard accountId={id} />
        <RiskDecisionsCard accountId={id} />
      </div>
    </>
  );
}

/** What a person should look at first. Only what the services report; when nothing does, nothing is shown. */
function AttentionCard({ account }: { account: Schemas["Account"] }) {
  const id = account.account_id;
  const orders = useOrders(id);
  const portfolio = usePortfolio(id);
  const policy = useRiskPolicy(id);
  const risk = useRiskStatus(id);
  const bots = useBots(id);
  const unknown = orders.data?.filter((order) => order.state === "UNKNOWN").length ?? 0;
  const items: Array<{ key: string; text: string; href: Route; action: string }> = [];
  if (account.kind === "PAPER" && policy.data === null) {
    items.push({ key: "limits", text: "No risk limits are set, so no order can be placed yet.", href: "/risk", action: "Set limits" });
  }
  if (risk.data?.state === "REACHED") {
    items.push({ key: "loss", text: "A loss limit is reached, so orders that add risk are refused.", href: "/risk", action: "See the limits" });
  }
  if (unknown > 0) {
    items.push({
      key: "unknown",
      text: `The outcome of ${unknown === 1 ? "1 order" : `${unknown} orders`} is not known. Do not send it again.`,
      href: "/trade",
      action: "See orders",
    });
  }
  if (portfolio.data?.reconciliation_status === "EXCEPTION") {
    items.push({ key: "books", text: "The books of this account do not agree and need a review.", href: "/portfolio", action: "See portfolio" });
  }
  for (const bot of bots.data ?? []) {
    if (bot.state === "HALTED" || bot.state === "ERROR") {
      items.push({
        key: bot.bot_id,
        text: `${bot.name}: ${bot.state_reason ?? BOT_STATE[bot.state]}`,
        href: `/bots/${bot.bot_id}` as Route,
        action: "Open the bot",
      });
    }
  }
  if (items.length === 0) return null;
  return (
    <section aria-label="Needs your attention" className="mb-4 rounded-xl bg-warning-soft px-4 py-3 text-warning">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
        Needs your attention
      </h2>
      <ul className="mt-1 divide-y divide-warning/20">
        {items.map((item) => (
          <li key={item.key} className="flex flex-wrap items-center justify-between gap-x-4 py-1.5 text-sm">
            <span>{item.text}</span>
            <Link href={item.href} className="inline-flex min-h-11 items-center font-medium underline underline-offset-4 sm:min-h-0">
              {item.action}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** How many of the simulated market's prices are current. Markets that are closed count as not current. */
function PricesRow() {
  const instruments = useInstruments({ q: "", assetClass: "", venue: PRICED_VENUE });
  const ids = instruments.data?.pages[0]?.items.map((item) => item.instrument_id) ?? [];
  const quotes = useQuotes(ids);
  const current = quotes.data?.filter((quote) => quote.last && !quote.stale).length ?? 0;
  return (
    <li className="flex items-start justify-between gap-3">
      <span>Simulated prices</span>
      {instruments.isError || quotes.isError ? (
        <Badge tone="warning">Unknown</Badge>
      ) : !quotes.data ? (
        <span className="text-fg-muted">Checking…</span>
      ) : (
        <Badge tone={current === 0 ? "warning" : "neutral"} title="The others are out of date, for example because their market is closed.">
          {current} of {quotes.data.length} current
        </Badge>
      )}
    </li>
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
        <PortfolioSummary data={data} />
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
        <PricesRow />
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
              <Badge title={surface.reason_code}>{surface.reason_code === "ROLE_NOT_PERMITTED" ? copy.notInRole : copy.notAvailableYet}</Badge>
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

export const ORDER_TONE: Partial<Record<Order["state"], Tone>> = {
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

export const BOT_TONE: Record<Bot["state"], Tone> = {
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
        <Empty title="No bots on this account">A bot follows the rules of one of your strategies.</Empty>
      ) : (
        <ul className="divide-y divide-line">
          {bots.data.map((bot) => (
            <li key={bot.bot_id} className="flex items-center justify-between gap-3 py-2 text-sm first:pt-0 last:pb-0">
              <span className="min-w-0">
                <Link href={`/bots/${bot.bot_id}`} className="block truncate font-medium text-accent-text hover:underline">
                  {bot.name}
                </Link>
                <span className="text-xs text-fg-muted">
                  {STRATEGY_KIND[bot.kind] ?? humanize(bot.kind)}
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
    cell: (decision) => decision.reason_codes.filter((code) => code !== "OK").map(reasonText).join(", ") || "Within the limits",
  },
  {
    key: "failed",
    header: "Checks failed",
    cell: (decision) =>
      decision.checks
        .filter((check) => !check.passed)
        .map((check) => riskCheckText(check.check))
        .join(", ") || "None",
  },
  { key: "policy", header: "Policy version", numeric: true, cell: (decision) => decision.policy_version },
  { key: "when", header: "Decided", cell: (decision) => <span className="num">{formatDateTime(decision.decided_at)}</span> },
];
