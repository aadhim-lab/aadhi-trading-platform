"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import { ArrowLeft, Upload } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { buttonClass } from "@/components/ui/button";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField } from "@/components/ui/field";
import { MoneyText, PnlText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { ACCOUNT_KIND, CHECKUP_GROUP, FEE_BASIS, copy } from "@/lib/copy";
import { formatHeld, formatIndianDate, formatPercent, formatQuantity } from "@/lib/format";
import { useTradeCheckup } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Checkup = Schemas["TradeCheckup"];
type Results = Schemas["CheckupResults"];
type Group = Schemas["CheckupGroup"];
type Traded = Schemas["CheckupInstrument"];
type Comparison = Schemas["CheckupComparison"];

const DAY_MS = 86_400_000;
const PERIODS = [
  { days: 0, label: "Everything you imported" },
  { days: 365, label: "The last 12 months" },
  { days: 90, label: "The last 90 days" },
] as const;

const trades = (count: number) => (count === 1 ? "1 trade" : `${count} trades`);

export function CheckupScreen() {
  const { account, isLoading, error, retry } = useAccount();
  return (
    <>
      <Link href="/portfolio" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.portfolio}
      </Link>
      <PageHeader title={copy.checkup}>
        {account ? (
          <>
            <span>{account.name}</span>
            <Badge>{ACCOUNT_KIND[account.kind]}</Badge>
          </>
        ) : null}
      </PageHeader>
      {isLoading ? (
        <Loading rows={6} label="Loading the account" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : account?.kind !== "IMPORTED" ? (
        <Card>
          <Empty
            title="This looks at trades you imported"
            action={
              <Link href="/accounts" className={buttonClass("primary")}>
                Go to {copy.accounts}
              </Link>
            }
          >
            Choose an imported account at the top, or make one and add the trade file of your broker.
          </Empty>
        </Card>
      ) : (
        <Report key={account.account_id} accountId={account.account_id} />
      )}
    </>
  );
}

function Report({ accountId }: { accountId: string }) {
  const [days, setDays] = useState(0);
  // Fixed when it is chosen: a start that moved with the clock would ask again all the time.
  const [from, setFrom] = useState<string | null>(null);
  const checkup = useTradeCheckup(accountId, from);
  return (
    <div className="space-y-4">
      <div className="max-w-xs">
        <SelectField
          label="Period"
          value={days}
          onChange={(event) => {
            const chosen = Number(event.target.value);
            setDays(chosen);
            setFrom(chosen ? new Date(Date.now() - chosen * DAY_MS).toISOString() : null);
          }}
        >
          {PERIODS.map((period) => (
            <option key={period.days} value={period.days}>
              {period.label}
            </option>
          ))}
        </SelectField>
      </div>
      {checkup.isPending ? (
        <Card>
          <Loading rows={6} label="Working out the check-up" />
        </Card>
      ) : checkup.isError ? (
        <Card>
          <Failure error={checkup.error} onRetry={() => void checkup.refetch()} what="the check-up" />
        </Card>
      ) : (
        <Found data={checkup.data} everything={from === null} />
      )}
    </div>
  );
}

function Found({ data, everything }: { data: Checkup; everything: boolean }) {
  if (data.orders === 0 && data.results.length === 0) {
    return (
      <Card>
        <Empty
          title={everything ? "No trades yet" : "No trades in this period"}
          action={
            everything ? (
              <Link href="/import" className={buttonClass("primary")}>
                <Upload aria-hidden="true" className="size-4" />
                {copy.importTrades}
              </Link>
            ) : undefined
          }
        >
          {everything ? "Add the trade file of your broker to see what it shows." : "Choose a longer period."}
        </Empty>
      </Card>
    );
  }
  return (
    <>
      <p className="flex flex-wrap items-center gap-2 text-sm text-fg-muted">
        <span>
          {data.orders === 1 ? "1 order" : `${data.orders} orders`}
          {data.first_trade_at && data.last_trade_at ? `, ${formatIndianDate(data.first_trade_at)} to ${formatIndianDate(data.last_trade_at)}` : ""}
        </span>
        {data.simulated ? <SimulatedBadge /> : null}
      </p>
      <SharingNotice text={data.sharing_notice} />
      {data.results.length === 0 ? (
        <Card>
          <Empty title="No closed trade yet">A trade has a result once what was bought is sold, or the other way round.</Empty>
        </Card>
      ) : (
        data.results.map((results) => <CurrencyBlock key={results.currency} results={results} minimum={data.minimum_cases} />)
      )}
      <LeftOutCard left={data.left_out} />
      <MethodCard data={data} />
    </>
  );
}

function CurrencyBlock({ results, minimum }: { results: Results; minimum: number }) {
  const money = (amount: string) => ({ amount, currency: results.currency });
  const after = results.basis === "AFTER_CHARGES";
  const turned = results.turned_by_charges ?? 0;
  const none = <span className="text-fg-muted">None</span>;
  return (
    <>
      <Card title={`Results in ${results.currency}`} aside={<Badge tone={after ? "neutral" : "warning"}>{after ? "After estimated charges" : "Before charges"}</Badge>}>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-4">
          <Stat label="Result" hint={after ? undefined : "The charges of some trades are not known, so none are taken off."}>
            <PnlText value={money(results.result)} />
          </Stat>
          <Stat label="Before charges">
            <PnlText value={money(results.result_before_charges)} />
          </Stat>
          <Stat label="Charges" hint={after ? "An estimate, for buying and selling." : undefined}>
            {results.charges ? <MoneyText value={money(results.charges)} /> : <span className="text-fg-muted">Not known</span>}
          </Stat>
          <Stat label="Closed trades" hint={`${results.gains} gained, ${results.losses} lost`}>
            {results.trades}
          </Stat>
        </dl>
        {turned > 0 ? (
          <p className="mt-4 text-sm">
            {turned === 1 ? "1 trade gained before charges and did not after them." : `${turned} trades gained before charges and did not after them.`}
          </p>
        ) : null}
      </Card>
      <Card title="Gains and losses side by side" flush>
        <SideBySide
          caption="Gains and losses side by side"
          heads={["Gains", "Losses"]}
          rows={[
            { label: "Trades", cells: [results.gains, results.losses] },
            {
              label: "Average",
              cells: [
                results.average_gain ? <PnlText key="g" value={money(results.average_gain)} /> : none,
                results.average_loss ? <PnlText key="l" value={money(results.average_loss)} /> : none,
              ],
            },
            {
              label: "Largest",
              cells: [
                results.largest_gain ? <PnlText key="g" value={money(results.largest_gain)} /> : none,
                results.largest_loss ? <PnlText key="l" value={money(results.largest_loss)} /> : none,
              ],
            },
            {
              label: "Typical time held",
              cells: [formatHeld(results.median_seconds_held_gains), formatHeld(results.median_seconds_held_losses)],
            },
          ]}
        />
        <p className="border-t border-line px-4 py-3 text-xs text-fg-muted">Typical means the middle one: half were held for longer and half for less.</p>
      </Card>
      <GroupsCard results={results} />
      <HabitsCard results={results} minimum={minimum} />
      <InstrumentsCard results={results} />
    </>
  );
}

interface SideRow {
  label: string;
  cells: readonly [ReactNode, ReactNode];
}

/** Two sides of one question. Small enough to stay a table on a phone. */
function SideBySide({ caption, heads, rows }: { caption: string; heads: readonly [string, string]; rows: readonly SideRow[] }) {
  return (
    <table className="w-full border-collapse text-sm">
      <caption className="sr-only">{caption}</caption>
      <thead>
        <tr className="border-b border-line text-right text-xs text-fg-muted">
          <td />
          {heads.map((head) => (
            <th key={head} scope="col" className="px-4 py-2 font-medium">
              {head}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.label} className="border-b border-line last:border-0">
            <th scope="row" className="px-4 py-2.5 text-left font-normal text-fg-muted">
              {row.label}
            </th>
            {row.cells.map((cell, side) => (
              <td key={heads[side]} className="num px-4 py-2.5 text-right">
                {cell}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function GroupsCard({ results }: { results: Results }) {
  const columns: ReadonlyArray<Column<Group>> = [
    { key: "group", header: "Time held", primary: true, cell: (group) => CHECKUP_GROUP[group.group] },
    { key: "trades", header: "Trades", numeric: true, cell: (group) => group.trades },
    { key: "gains", header: "Gained", numeric: true, cell: (group) => group.gains },
    { key: "result", header: "Result", numeric: true, cell: (group) => <PnlText value={{ amount: group.result, currency: results.currency }} /> },
  ];
  return (
    <Card title="By how long you held" flush>
      <DataList caption="By how long you held" columns={columns} rows={results.holding.filter((group) => group.trades > 0)} rowKey={(group) => group.group} />
    </Card>
  );
}

const HABIT: Record<Schemas["CheckupHabit"], string> = {
  QUICK_REENTRY: "Bought or opened again within an hour",
  POSITION_SIZE: "Typical size of the next order that opened or added",
  ORDERS_NEXT_DAY: "Orders on the next day you traded, on average",
};

function habitFigure(comparison: Comparison, value: string, currency: string): ReactNode {
  if (comparison.unit === "SHARE") return formatPercent(Decimal.from(value).mul("100").toString());
  if (comparison.unit === "AMOUNT") return <MoneyText value={{ amount: value, currency }} />;
  return formatQuantity(value);
}

function HabitsCard({ results, minimum }: { results: Results; minimum: number }) {
  const { opened_soon_after_loss: soon, comparisons, currency } = results;
  const cell = (comparison: Comparison, side: Schemas["CheckupSide"]) => (
    <>
      {side.value ? habitFigure(comparison, side.value, currency) : <span className="text-fg-muted">Too few</span>}
      <span className="block text-xs text-fg-muted">{side.cases === 1 ? "1 case" : `${side.cases} cases`}</span>
    </>
  );
  return (
    <Card title="After a loss and after a gain" flush>
      <SideBySide
        caption="After a loss and after a gain"
        heads={["After a loss", "After a gain"]}
        rows={comparisons.map((comparison) => ({
          label: HABIT[comparison.habit],
          cells: [cell(comparison, comparison.after_loss), cell(comparison, comparison.after_gain)],
        }))}
      />
      <div className="space-y-2 border-t border-line px-4 py-3 text-sm">
        {soon && soon.trades > 0 ? (
          <p>
            {trades(soon.trades)} opened within an hour after a loss: {soon.gains} gained. Together they came to <PnlText value={{ amount: soon.result, currency }} />.
          </p>
        ) : null}
        <p className="text-xs text-fg-muted">
          A figure is shown only with at least {minimum} cases on both sides. A difference does not show that one thing caused the other.
        </p>
      </div>
    </Card>
  );
}

function InstrumentsCard({ results }: { results: Results }) {
  const columns: ReadonlyArray<Column<Traded>> = [
    { key: "instrument", header: "Name", primary: true, cell: (row) => <InstrumentName id={row.instrument_id} /> },
    { key: "trades", header: "Trades", numeric: true, cell: (row) => row.trades },
    { key: "gains", header: "Gained", numeric: true, cell: (row) => row.gains },
    { key: "result", header: "Result", numeric: true, cell: (row) => <PnlText value={{ amount: row.result, currency: results.currency }} /> },
  ];
  const more = results.instruments_traded > results.instruments.length;
  return (
    <Card title="Largest results, gains and losses" flush>
      <DataList caption="Largest results, gains and losses" columns={columns} rows={results.instruments} rowKey={(row) => row.instrument_id} />
      {more ? (
        <p className="border-t border-line px-4 py-3 text-xs text-fg-muted">
          The {results.instruments.length} largest of {results.instruments_traded}.
        </p>
      ) : null}
    </Card>
  );
}

function LeftOutCard({ left }: { left: Checkup["left_out"] }) {
  const lines = [
    left.sales_without_purchase > 0 &&
      `${left.sales_without_purchase === 1 ? "1 order" : `${left.sales_without_purchase} orders`} sold shares that were not bought in the file. What they cost is not known, so that part has no result. Adding the earlier file completes it.`,
    left.ended_contracts > 0 &&
      `${left.ended_contracts === 1 ? "1 future or option" : `${left.ended_contracts} futures or options`} ended with no closing trade in the file. An option that ended worthless is one of these, so some losses may be missing.`,
    left.open_positions > 0 && `${left.open_positions === 1 ? "1 position is" : `${left.open_positions} positions are`} still held and not counted.`,
    left.orders_without_time > 0 &&
      `${left.orders_without_time === 1 ? "1 order has" : `${left.orders_without_time} orders have`} a date but no time. Those days are left out of what happened within an hour and of the size of the next order.`,
  ].filter((line): line is string => Boolean(line));
  if (lines.length === 0) return null;
  return (
    <Card title="What is not counted">
      <ul className="list-disc space-y-1 pl-5 text-sm">
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </Card>
  );
}

function MethodCard({ data }: { data: Checkup }) {
  return (
    <Card title="How this was worked out">
      <ul className="list-disc space-y-1 pl-5 text-sm text-fg-muted">
        {data.method.map((line) => (
          <li key={line}>{line}</li>
        ))}
        {(data.fee_schedules ?? []).map((schedule) => (
          <li key={schedule.version}>
            Rates used: <span className="num">{schedule.version}</span>. {FEE_BASIS[schedule.basis]}.
          </li>
        ))}
      </ul>
      <p className="mt-3 text-sm font-medium">{data.notice}</p>
    </Card>
  );
}
