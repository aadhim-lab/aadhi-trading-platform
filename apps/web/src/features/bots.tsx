"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { MoneyText, PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { BOT_OUTCOME, BOT_STATE, MANDATE_STATUS, STRATEGY_KIND, copy, humanize } from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { useBot, useBots, useControlBot, useMandates, useMe, useStrategyVersion, type BotAction } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { BotTrackRecordCard } from "./bot-track-record";
import { BOT_TONE } from "./home";
import { InstrumentName } from "./instrument-name";
import { NoAccountYet } from "./next-steps";
import { OrderDialog, OrdersCard } from "./orders";
import { PriceGapWatchCard } from "./price-gap-watch";
import { Notice } from "./trade";
import { isApproved } from "./version-approval";

type Bot = Schemas["Bot"];
type Activity = Schemas["BotActivity"];

const kindOf = (kind: Schemas["StrategyKind"]) => STRATEGY_KIND[kind] ?? humanize(kind);

export function BackToBots() {
  return (
    <Link href="/bots" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
      <ArrowLeft aria-hidden="true" className="size-4" />
      {copy.bots}
    </Link>
  );
}

/** When the bot looks at the market, in words. */
export function scheduleText(schedule: Schemas["BotSchedule"]): string {
  const zone = schedule.timezone ?? "Asia/Kolkata";
  switch (schedule.kind) {
    case "CONTINUOUS":
      return "All day, every day";
    case "MARKET_HOURS":
      return `Monday to Friday, 09:15 to 15:30 (${zone})`;
    case "INTERVAL": {
      const seconds = schedule.interval_seconds ?? 0;
      if (seconds > 0 && seconds % 3600 === 0) return seconds === 3600 ? "Every hour" : `Every ${seconds / 3600} hours`;
      if (seconds > 0 && seconds % 60 === 0) return seconds === 60 ? "Every minute" : `Every ${seconds / 60} minutes`;
      return `Every ${seconds} seconds`;
    }
    case "CRON": {
      const daily = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(schedule.cron ?? "");
      if (daily) return `Once a day at ${daily[2]!.padStart(2, "0")}:${daily[1]!.padStart(2, "0")} (${zone})`;
      return `${schedule.cron} (${zone})`;
    }
  }
}

function StateBadge({ bot }: { bot: Bot }) {
  return <Badge tone={BOT_TONE[bot.state]}>{BOT_STATE[bot.state]}</Badge>;
}

const COLUMNS: ReadonlyArray<Column<Bot>> = [
  {
    key: "name",
    header: "Bot",
    primary: true,
    cell: (bot) => (
      <span className="flex flex-wrap items-center gap-2">
        <Link href={`/bots/${bot.bot_id}`} className="font-semibold text-accent-text hover:underline">
          {bot.name}
        </Link>
        {bot.simulated ? <SimulatedBadge /> : null}
        <SharingNotice text={bot.sharing_notice} />
      </span>
    ),
  },
  { key: "kind", header: "Type", cell: (bot) => kindOf(bot.kind) },
  {
    key: "state",
    header: "Status",
    cell: (bot) => (
      <span className="flex flex-wrap items-center gap-1">
        <StateBadge bot={bot} />
        {bot.stand_by_reason ? <Badge>Waiting</Badge> : null}
      </span>
    ),
  },
  { key: "capital", header: "Capital", numeric: true, cell: (bot) => (bot.capital ? <MoneyText value={bot.capital} /> : "Not known") },
  {
    key: "pnl",
    header: "Realised, after costs",
    numeric: true,
    cell: (bot) => (bot.realized_pnl ? <span className="whitespace-nowrap"><PnlText value={bot.realized_pnl} /></span> : "Not known"),
  },
  { key: "next", header: "Next look", cell: (bot) => (bot.next_run_at ? <span className="num">{formatDateTime(bot.next_run_at)}</span> : <span className="text-fg-muted">None planned</span>) },
];

export function BotsScreen() {
  const { account, isLoading, error, retry } = useAccount();
  const bots = useBots(account?.account_id ?? null);
  const me = useMe();
  if (isLoading) return <Loading rows={6} label="Loading the account" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;
  const mayAct = account?.kind === "PAPER" && canTrade(me.data?.membership.roles ?? []);
  const create = mayAct ? (
    <Link href="/bots/new" className={buttonClass("primary")}>
      New bot
    </Link>
  ) : null;
  return (
    <>
      <PageHeader title={copy.bots} actions={bots.data && bots.data.length > 0 ? create : null}>
        <span>A bot follows the rules of one strategy. It runs on the server and keeps running when you close this page.</span>
      </PageHeader>
      <Card flush>
        {!account ? (
          <NoAccountYet />
        ) : bots.isPending ? (
          <Loading label="Loading bots" />
        ) : bots.isError ? (
          <Failure error={bots.error} onRetry={() => void bots.refetch()} what="bots" />
        ) : bots.data.length === 0 ? (
          <Empty
            title="No bots on this account"
            action={
              mayAct ? (
                <span className="flex flex-wrap justify-center gap-2">
                  <Link href="/start" className={buttonClass("primary")}>
                    {copy.guidedStart}
                  </Link>
                  <Link href="/bots/new" className={buttonClass("secondary")}>
                    New bot
                  </Link>
                </span>
              ) : null
            }
          >
            {account.kind === "PAPER"
              ? "You choose the strategy, the instruments and how much it may use and lose. Every order still passes the risk check."
              : "This account holds imported history. Choose a paper account at the top of the page to run a bot."}
          </Empty>
        ) : (
          <DataList caption="Bots" columns={COLUMNS} rows={bots.data} rowKey={(bot) => bot.bot_id} />
        )}
      </Card>
      <BotTrackRecordCard accountId={account?.account_id ?? null} />
      <PriceGapWatchCard />
    </>
  );
}

export function BotScreen({ botId }: { botId: string }) {
  const bot = useBot(botId);
  const [order, setOrder] = useState<string | null>(null);
  if (bot.isPending) {
    return (
      <>
        <BackToBots />
        <Loading rows={6} label="Loading the bot" />
      </>
    );
  }
  // A status read earlier is not shown as current once reading fails.
  if (bot.isError) {
    return (
      <>
        <BackToBots />
        <Failure error={bot.error} onRetry={() => void bot.refetch()} what="this bot" />
      </>
    );
  }
  const data = bot.data;
  return (
    <>
      <BackToBots />
      <PageHeader title={data.name} actions={<Controls bot={data} />}>
        <StateBadge bot={data} />
        <Badge>{kindOf(data.kind)}</Badge>
        {data.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      {data.state_reason ? (
        <p
          role="status"
          className={
            data.state === "HALTED" || data.state === "ERROR"
              ? "mb-4 rounded-lg bg-negative-soft px-3 py-2 text-sm text-negative"
              : "mb-4 text-sm text-fg-muted"
          }
        >
          {data.state_reason}
        </p>
      ) : null}
      {data.guided_start_id ? (
        <p className="mb-4 text-sm">
          {data.stand_by_reason ? <span className="font-medium">Waiting: {data.stand_by_reason} </span> : null}
          <Link href={`/start?plan=${data.guided_start_id}`} className="font-medium text-accent-text hover:underline">
            See the autopilot this bot belongs to
          </Link>
        </p>
      ) : null}
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="min-w-0 space-y-4">
          <MoneyCard bot={data} />
          {data.price_gaps ? <GapsCard gaps={data.price_gaps} /> : null}
          <ActivityCard activity={data.recent_activity ?? []} onOpen={setOrder} />
          <OrdersCard accountId={data.account_id} botId={data.bot_id} onOpen={setOrder} />
        </div>
        <div className="space-y-4">
          <RulesCard bot={data} />
          <BoundsCard bot={data} />
        </div>
      </div>
      <OrderDialog orderId={order} onOpen={setOrder} onClose={() => setOrder(null)} />
    </>
  );
}

const ACTIONS: Record<Bot["state"], readonly BotAction[]> = {
  STOPPED: ["start"],
  ERROR: ["start", "stop"],
  STARTING: ["stop"],
  RUNNING: ["pause", "stop"],
  PAUSED: ["resume", "stop"],
  HALTED: ["resume", "stop"],
};
const ACTION: Record<BotAction, { label: string; title: string; text: string }> = {
  start: {
    label: "Start",
    title: "Start this bot",
    text: "It decides after each finished candle, or at every look for a price gap bot, and places simulated orders inside its bounds, without asking each time. It keeps running until you stop it.",
  },
  resume: {
    label: "Resume",
    title: "Resume this bot",
    text: "It carries on from the next finished candle or look. If it was halted, read the reason first: the same thing can halt it again.",
  },
  pause: { label: "Pause", title: "Pause this bot", text: "It places no new orders. Orders already waiting in the market stay there and can still fill." },
  stop: {
    label: "Stop",
    title: "Stop this bot",
    text: "It places no new orders and its waiting orders are cancelled. What it holds is kept in the account; sell it on the Trade screen if you do not want it.",
  },
};

function useMandate(bot: Bot) {
  const mandates = useMandates(bot.account_id);
  return { mandates, mandate: mandates.data?.find((item) => item.mandate_id === bot.mandate_id) };
}

function Controls({ bot }: { bot: Bot }) {
  const me = useMe();
  const { mandate } = useMandate(bot);
  const version = useStrategyVersion(bot.strategy_version_id);
  const [action, setAction] = useState<BotAction | null>(null);
  const control = useControlBot(bot.bot_id);
  const { keyFor, reset } = useIdempotencyKey();
  if (!canTrade(me.data?.membership.roles ?? [])) return null;
  // Risk refuses every order without an approved permission, so starting would only halt the bot.
  // The same holds for a strategy version that nobody approved.
  const barred = (mandate !== undefined && mandate.status !== "APPROVED") || (version.data !== undefined && !isApproved(version.data.version));
  const close = () => {
    setAction(null);
    control.reset();
    reset();
  };
  return (
    <>
      {ACTIONS[bot.state].map((name) => (
        <Button
          key={name}
          variant={name === "start" || name === "resume" ? "primary" : "secondary"}
          disabled={barred && (name === "start" || name === "resume")}
          onClick={() => setAction(name)}
        >
          {ACTION[name].label}
        </Button>
      ))}
      <Dialog open={action !== null} onClose={close} title={action ? ACTION[action].title : ""} tone={action === "stop" ? "danger" : "neutral"}>
        {action ? (
          <div className="space-y-4 text-sm">
            <p>{ACTION[action].text}</p>
            <FormError error={control.error} />
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button onClick={close}>Not now</Button>
              <Button
                variant={action === "stop" ? "danger" : "primary"}
                busy={control.isPending}
                onClick={() => control.mutate({ action, key: keyFor({ action }) }, { onSuccess: close })}
              >
                {ACTION[action].title}
              </Button>
            </div>
          </div>
        ) : null}
      </Dialog>
    </>
  );
}

function MoneyCard({ bot }: { bot: Bot }) {
  const holdings = bot.holdings ?? [];
  const unknown = <span className="text-fg-muted">Not known</span>;
  return (
    <Card title="The bot's own money" aside={bot.simulated ? <SimulatedBadge /> : null}>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Given to it">{bot.capital ? <MoneyText value={bot.capital} /> : unknown}</Stat>
        <Stat label="Cash left">{bot.cash ? <MoneyText value={bot.cash} /> : unknown}</Stat>
        <Stat label="Realised, after costs">{bot.realized_pnl ? <PnlText value={bot.realized_pnl} /> : unknown}</Stat>
        <Stat label="Costs so far">{bot.fees_paid ? <MoneyText value={bot.fees_paid} /> : unknown}</Stat>
      </dl>
      <SharingNotice text={bot.sharing_notice} className="mt-3" />
      <h3 className="mt-5 mb-1 text-sm font-semibold">What it holds</h3>
      {holdings.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing now.</p>
      ) : (
        <ul className="divide-y divide-line text-sm">
          {holdings.map((held) => (
            <li key={held.instrument_id} className="flex flex-wrap items-baseline justify-between gap-x-4 py-2">
              <InstrumentName id={held.instrument_id} />
              <span className="num">
                {formatQuantity(held.quantity)} at <MoneyText value={held.average_cost} />
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

type Route = Schemas["BotGapRoute"];
const percent = (value: string | null | undefined) => (value === null || value === undefined ? "Not known" : `${formatQuantity(value)}%`);

const ROUTES: ReadonlyArray<Column<Route>> = [
  {
    key: "way",
    header: "Buy, then sell",
    primary: true,
    cell: (route) => (
      <span className="flex flex-wrap items-baseline gap-x-2">
        <InstrumentName id={route.buy_instrument_id} />
        <span className="text-fg-muted">then</span>
        <InstrumentName id={route.sell_instrument_id} />
      </span>
    ),
  },
  { key: "gap", header: "Gap", numeric: true, cell: (route) => percent(route.gap_pct) },
  { key: "costs", header: "Costs", numeric: true, cell: (route) => percent(route.costs_pct) },
  { key: "net", header: "Would be left", numeric: true, cell: (route) => percent(route.net_pct) },
  { key: "why", header: "Why", cell: (route) => route.reason },
];

function GapsCard({ gaps }: { gaps: Schemas["BotPriceGaps"] }) {
  const paying = gaps.routes.filter((route) => route.pays).length;
  return (
    <Card title="Price gaps" aside={gaps.simulated ? <SimulatedBadge /> : null}>
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Looks">{gaps.looks}</Stat>
        <Stat label="Gaps that would pay">{gaps.gaps_seen}</Stat>
        <Stat label="Gone too soon">{gaps.gaps_gone}</Stat>
        <Stat label="Trades">{gaps.trades}</Stat>
        <Stat label="Sales that fell short">{gaps.failed_sales}</Stat>
        <Stat label="Result after real charges">
          <PnlText value={gaps.result_after_real_costs} />
        </Stat>
        <Stat label="It asks for at least">{percent(gaps.asked_pct)}</Stat>
      </dl>
      <p className="mt-3 text-sm text-fg-muted">
        The result counts finished trades only, with the fees and taxes a real exchange would charge. What it holds can lose far more than the gaps bring in.
      </p>
      {gaps.stop_note ? (
        <p role="status" className="mt-3 text-sm font-semibold">
          {gaps.stop_note}
        </p>
      ) : null}
      <h3 className="mt-5 mb-1 text-sm font-semibold">
        Last look{gaps.as_of ? <span className="num font-normal text-fg-muted">, {formatDateTime(gaps.as_of)}</span> : null}
      </h3>
      {gaps.routes.length === 0 ? (
        <p className="text-sm text-fg-muted">It has not compared any prices yet.</p>
      ) : (
        <>
          <p className="mb-2 text-sm">
            {gaps.routes.length} ways round compared, {paying === 0 ? "none" : paying} would pay.
          </p>
          <DataList caption="Ways round, best first" columns={ROUTES} rows={gaps.routes} rowKey={(route) => `${route.buy_instrument_id}-${route.sell_instrument_id}`} />
        </>
      )}
      <p className="mt-3 text-sm text-fg-muted">{gaps.statement}</p>
    </Card>
  );
}

const OUTCOME_TONE: Record<Activity["outcome"], Tone> = {
  ORDERED: "accent",
  NO_ACTION: "neutral",
  SKIPPED: "neutral",
  HALTED: "negative",
  FAILED: "negative",
  CONTROL: "neutral",
};

function ActivityCard({ activity, onOpen }: { activity: readonly Activity[]; onOpen: (orderId: string) => void }) {
  return (
    <Card title="What it did, newest first" aside={<span>Also when it did nothing</span>}>
      {activity.length === 0 ? (
        <Empty title="Nothing yet" />
      ) : (
        <ol className="space-y-4">
          {activity.map((item, index) => (
            <li key={`${item.at}-${index}`} className="border-l-2 border-line pl-4 text-sm">
              <p className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
                <Badge tone={item.alert ? "negative" : OUTCOME_TONE[item.outcome]}>{BOT_OUTCOME[item.outcome]}</Badge>
                <span className="num text-xs text-fg-muted">{formatDateTime(item.at)}</span>
              </p>
              <p className="mt-1">{item.summary}</p>
              {item.order_ids && item.order_ids.length > 0 ? (
                <p className="mt-1 flex flex-wrap gap-2">
                  {item.order_ids.map((orderId, at) => (
                    <Button key={orderId} size="sm" onClick={() => onOpen(orderId)}>
                      {item.order_ids!.length === 1 ? "See the order" : `See order ${at + 1}`}
                    </Button>
                  ))}
                </p>
              ) : null}
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="shrink-0 text-fg-muted">{label}</dt>
      <dd className="min-w-0 text-right font-medium">{children}</dd>
    </div>
  );
}

function RulesCard({ bot }: { bot: Bot }) {
  const version = useStrategyVersion(bot.strategy_version_id);
  return (
    <Card title="What it follows">
      <dl className="space-y-2 text-sm">
        <Fact label="Strategy">
          {version.data ? (
            <Link href={`/strategies/${version.data.strategy_id}`} className="text-accent-text hover:underline">
              {version.data.name}, version {version.data.version.version}
            </Link>
          ) : version.isError ? (
            "Could not be read"
          ) : (
            "Loading…"
          )}
        </Fact>
        <Fact label="Instruments">
          <span className="flex flex-col items-end">
            {bot.instrument_ids.map((id) => (
              <InstrumentName key={id} id={id} />
            ))}
          </span>
        </Fact>
        <Fact label="Looks at the market">{scheduleText(bot.schedule)}</Fact>
        <Fact label="Next look">{bot.next_run_at ? <span className="num">{formatDateTime(bot.next_run_at)}</span> : "None planned"}</Fact>
        <Fact label="Last decision">{bot.last_decision_at ? <span className="num">{formatDateTime(bot.last_decision_at)}</span> : "None yet"}</Fact>
      </dl>
      {version.data && !isApproved(version.data.version) ? (
        <div className="mt-3">
          <Notice>
            <p>
              {version.data.version.review
                ? "This version was rejected, so no bot can be started on it. Create a new bot on an approved version."
                : "This version has not been approved, so no bot can be started on it."}
            </p>
            <Link href={`/strategies/${version.data.strategy_id}`} className="font-medium text-accent-text hover:underline">
              Go to its approval
            </Link>
          </Notice>
        </div>
      ) : null}
    </Card>
  );
}

function BoundsCard({ bot }: { bot: Bot }) {
  const { mandates, mandate } = useMandate(bot);
  return (
    <Card title="What it may do" aside={mandate ? <Badge tone={mandate.status === "APPROVED" ? "positive" : "warning"}>{MANDATE_STATUS[mandate.status]}</Badge> : null}>
      {mandates.isPending ? (
        <Loading rows={3} label="Loading the bot's permission" />
      ) : mandates.isError ? (
        <Failure error={mandates.error} onRetry={() => void mandates.refetch()} what="the bot's permission" />
      ) : !mandate ? (
        <p className="text-sm">The permission of this bot was not found. The risk check refuses its orders.</p>
      ) : (
        <div className="space-y-3">
          <dl className="space-y-2 text-sm">
            <Fact label="Most it may invest">
              <MoneyText value={mandate.terms.max_capital} />
            </Fact>
            <Fact label="Largest loss">
              <MoneyText value={mandate.terms.max_loss} />
            </Fact>
            <Fact label="Until">
              <span className="num">{formatDateTime(mandate.terms.expires_at)}</span>
            </Fact>
          </dl>
          {mandate.status === "PROPOSED" ? (
            <Notice>
              <p>Someone else with the authority to set limits has to approve this before the bot can start.</p>
            </Notice>
          ) : mandate.status !== "APPROVED" ? (
            <Notice>
              <p>
                {mandate.status === "EXPIRED"
                  ? "This permission has ended, so the bot buys nothing more. While it runs, it still sells what it holds by its own rules. Create a new bot to go on."
                  : "This permission was withdrawn, so the bot can place no more orders, not even to sell. Create a new bot to go on."}
              </p>
            </Notice>
          ) : null}
          <Link href="/risk" className="text-sm font-medium text-accent-text hover:underline">
            See or withdraw it on the Risk screen
          </Link>
        </div>
      )}
    </Card>
  );
}
