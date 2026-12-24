"use client";

import type { Schemas } from "@aadhi/contracts";
import { Decimal } from "@aadhi/sdk";
import { ArrowLeft } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField, TextField } from "@/components/ui/field";
import { Freshness, MoneyText, useNow } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { OPEN_ORDER_STATES, REBALANCE_ACTION, copy, reasonText } from "@/lib/copy";
import { formatDay, formatMoney, formatPercent, formatQuantity, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useInstrument, useMandates, useOrders, useProposeRebalance, useStrategyVersion } from "@/lib/queries";
import { readWeights, type Spec } from "@/lib/spec";
import { InstrumentName } from "./instrument-name";
import { useOrderReview } from "./order-ticket";
import { TicketGate } from "./trade";

type Account = Schemas["Account"];
type Mandate = Schemas["Mandate"];
type Line = Schemas["RebalanceLine"];
type Proposal = Schemas["RebalanceProposal"];

const HUNDRED = "100";
/** Prices and holdings move. After this long the proposal is worked out again before anything is ordered from it. */
const PROPOSAL_GOOD_FOR_MS = 120_000;

export function RebalanceScreen() {
  const { account, isLoading, error, retry } = useAccount();
  return (
    <>
      <Link href="/portfolio" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.portfolio}
      </Link>
      <PageHeader title="Rebalance">
        <span>See which orders would bring {account?.name ?? "the account"} to the shares you want. Nothing is ordered until you confirm each one.</span>
        {account?.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      {isLoading ? (
        <Loading rows={6} label="Loading the account" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : !account ? (
        <Card>
          <Empty
            title="You have no account yet"
            action={
              <Link href="/accounts" className={buttonClass("primary")}>
                Go to {copy.accounts}
              </Link>
            }
          />
        </Card>
      ) : (
        <TicketGate key={account.account_id} account={account}>
          <Permitted account={account} />
        </TicketGate>
      )}
    </>
  );
}

function Permitted({ account }: { account: Account }) {
  const mandates = useMandates(account.account_id);
  const now = useNow(30_000);
  if (mandates.isPending) return <Loading rows={6} label="Loading permissions" />;
  if (mandates.isError) return <Failure error={mandates.error} onRetry={() => void mandates.refetch()} what="permissions" />;
  const usable = mandates.data.filter((item) => item.status === "APPROVED" && item.terms.mode === "PAPER" && Date.parse(item.terms.expires_at) > now);
  if (usable.length === 0) {
    return (
      <Card>
        <Empty
          title="No approved permission for this account"
          action={
            <Link href="/bots/new" className={buttonClass("primary")}>
              Set up a bot
            </Link>
          }
        >
          A proposal stays inside a permission: its instruments, its money and its end date. You give one when you set up a bot.
        </Empty>
      </Card>
    );
  }
  return <Workbench account={account} mandates={usable} />;
}

function Workbench({ account, mandates }: { account: Account; mandates: readonly Mandate[] }) {
  const [mandateId, setMandateId] = useState(mandates[0]!.mandate_id);
  const [proposal, setProposal] = useState<{ data: Proposal; at: number } | null>(null);
  const [placed, setPlaced] = useState<Readonly<Record<string, string>>>({});
  const mandate = mandates.find((item) => item.mandate_id === mandateId) ?? mandates[0]!;
  const order = useOrderReview({
    account,
    onPlaced: (orderId, request) => setPlaced((before) => ({ ...before, [request.client_order_id]: orderId })),
    // The order ID of a refused line is used up; a new proposal brings a new one.
    onRefused: () => setProposal(null),
  });
  if (order.unconfirmed) return <Card title="Check this order first">{order.unconfirmed}</Card>;
  return (
    <div className="grid items-start gap-4 xl:grid-cols-[24rem_minmax(0,1fr)]">
      <Card title="What you want to hold">
        <SelectField
          label="Permission to stay inside"
          value={mandate.mandate_id}
          onChange={(event) => {
            setMandateId(event.target.value);
            setProposal(null);
          }}
        >
          {mandates.map((item) => (
            <option key={item.mandate_id} value={item.mandate_id}>
              Up to {formatMoney(item.terms.max_capital)}, until {formatDay(item.terms.expires_at.slice(0, 10))}
            </option>
          ))}
        </SelectField>
        <Targets key={mandate.mandate_id} account={account} mandate={mandate} onProposed={(data) => setProposal({ data, at: Date.now() })} />
      </Card>
      <div className="space-y-4">
        <OpenOrders accountId={account.account_id} />
        <FormError error={order.error} />
        {proposal ? (
          <ProposalCard data={proposal.data} at={proposal.at} placed={placed} checking={order.checking} onReview={order.start} />
        ) : (
          <Card>
            <Empty title="No proposal yet">Enter the shares you want and choose “Show the orders”.</Empty>
          </Card>
        )}
      </div>
      {order.dialog}
    </div>
  );
}

/** A proposal counts what is held, not what is still on its way, so a second one could buy the same twice. */
function OpenOrders({ accountId }: { accountId: string }) {
  const orders = useOrders(accountId);
  const open = orders.data?.filter((item) => OPEN_ORDER_STATES.has(item.state) || item.state === "UNKNOWN").length ?? 0;
  if (open === 0) return null;
  return (
    <p role="status" className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
      {open === 1 ? "1 order is" : `${open} orders are`} not finished yet. A proposal does not count {open === 1 ? "it" : "them"}, so wait or cancel
      before you order more.{" "}
      <Link href="/trade" className="font-medium underline">
        See orders
      </Link>
    </p>
  );
}

const share = (text: string) => plainDecimal(text);
/** From 0 to 100. Empty means: leave this instrument as it is. */
function shareError(text: string): string | undefined {
  const value = share(text);
  if (value === "" || /^0+(\.0+)?$/.test(value)) return undefined;
  if (!isPositiveDecimal(value) || Decimal.from(value).compare(HUNDRED) > 0) return "From 0 to 100.";
  return undefined;
}

function Targets({ account, mandate, onProposed }: { account: Account; mandate: Mandate; onProposed: (data: Proposal) => void }) {
  const { terms } = mandate;
  const versionId = terms.strategy_version_ids[0]!;
  const version = useStrategyVersion(versionId);
  const planned = version.data ? readWeights(version.data.version.spec as Spec) : null;
  const [typed, setTyped] = useState<Readonly<Record<string, string>>>({});
  const [capital, setCapital] = useState("");
  const propose = useProposeRebalance();
  const { keyFor, reset } = useIdempotencyKey();

  // A strategy that states shares fills them in; what the person typed wins.
  const textOf = (id: string) => typed[id] ?? planned?.[id] ?? "";
  const wanted = terms.instrument_ids.map((id) => ({ id, text: textOf(id) }));
  const valid = wanted.every(({ text }) => !shareError(text));
  const targets = valid ? wanted.filter(({ text }) => share(text) !== "").map(({ id, text }) => ({ instrument_id: id, weight_pct: share(text) })) : [];
  const total = targets.reduce((sum, target) => sum.add(target.weight_pct), Decimal.from("0"));
  const tooMuch = total.compare(HUNDRED) > 0;
  const money = plainDecimal(capital);
  const capitalError =
    money === "" ? undefined : !isPositiveDecimal(money) ? "Enter an amount above zero." : Decimal.from(money).compare(terms.max_capital.amount) > 0 ? "More than the permission allows." : undefined;
  const ready = targets.length > 0 && !tooMuch && !capitalError;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const body: Schemas["RebalanceRequest"] = {
      account_id: account.account_id,
      mandate_id: mandate.mandate_id,
      strategy_version_id: versionId,
      targets,
      ...(money ? { capital: { amount: money, currency: terms.max_capital.currency } } : {}),
    };
    // Each time is a new question: prices and holdings may have changed.
    reset();
    propose.mutate({ body, key: keyFor(body) }, { onSuccess: onProposed });
  }

  return (
    <form onSubmit={submit} noValidate className="mt-4 space-y-4">
      <TextField
        label={`Money to spread (${terms.max_capital.currency}, optional)`}
        inputMode="decimal"
        autoComplete="off"
        value={capital}
        error={capitalError}
        hint={`Left empty, all of ${formatMoney(terms.max_capital)} is used.`}
        onChange={(event) => setCapital(event.target.value)}
      />
      <fieldset className="space-y-3">
        <legend className="text-sm font-medium">Share of that money, in percent</legend>
        <p className="text-xs text-fg-muted">0 sells what is held. Left empty, an instrument stays as it is.</p>
        {wanted.map(({ id, text }) => (
          <ShareField key={id} id={id} value={text} onChange={(value) => setTyped((before) => ({ ...before, [id]: value }))} />
        ))}
      </fieldset>
      <p role="status" className={tooMuch ? "text-sm font-medium text-negative" : "text-sm text-fg-muted"}>
        Together <span className="num">{formatPercent(total.toString())}</span>
        {tooMuch ? ", which is more than 100%." : ". The rest is not used."}
      </p>
      <FormError error={propose.error} />
      <Button type="submit" variant="primary" className="w-full" busy={propose.isPending} disabled={!ready}>
        Show the orders
      </Button>
      <p className="text-xs text-fg-muted">This only works out a proposal. It places and reserves nothing, and it is not advice.</p>
    </form>
  );
}

function ShareField({ id, value, onChange }: { id: string; value: string; onChange: (value: string) => void }) {
  const instrument = useInstrument(id);
  return (
    <TextField
      label={instrument.data ? `${instrument.data.symbol} (${instrument.data.venue})` : id}
      inputMode="decimal"
      autoComplete="off"
      value={value}
      error={shareError(value)}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

const ACTION_TONE: Record<Line["action"], Tone> = { BUY: "accent", SELL: "accent", NONE: "neutral", BLOCKED: "warning" };

function ProposalCard({
  data,
  at,
  placed,
  checking,
  onReview,
}: {
  data: Proposal;
  at: number;
  placed: Readonly<Record<string, string>>;
  checking: boolean;
  onReview: (request: Schemas["OrderRequest"]) => void;
}) {
  const old = useNow(5_000) - at > PROPOSAL_GOOD_FOR_MS;
  const columns: ReadonlyArray<Column<Line>> = [
    { key: "instrument", header: "Instrument", primary: true, cell: (line) => <InstrumentName id={line.instrument_id} /> },
    { key: "target", header: "Wanted", numeric: true, cell: (line) => <Worth percent={line.target_weight_pct} value={line.target_value} /> },
    {
      key: "held",
      header: "Held now",
      numeric: true,
      cell: (line) => (
        <span className="flex flex-col">
          <span>{formatQuantity(line.current_quantity)}</span>
          {line.current_value ? <MoneyText value={line.current_value} className="text-xs text-fg-muted" /> : <span className="text-xs text-fg-muted">No price</span>}
        </span>
      ),
    },
    {
      key: "action",
      header: "Proposal",
      cell: (line) => (
        <span className="space-y-1">
          <Badge tone={ACTION_TONE[line.action]}>{REBALANCE_ACTION[line.action]}</Badge>
          {line.reason_codes.length > 0 ? <span className="block text-xs">{line.reason_codes.map(reasonText).join(", ")}</span> : null}
          {line.note ? <span className="block text-xs text-fg-muted">{line.note}</span> : null}
        </span>
      ),
    },
    {
      key: "order",
      header: "Quantity",
      numeric: true,
      cell: (line) =>
        line.order ? (
          <span className="flex flex-col">
            <span>{formatQuantity(line.quantity)}</span>
            {line.estimated_notional ? <MoneyText value={line.estimated_notional} className="text-xs text-fg-muted" /> : null}
          </span>
        ) : (
          <span className="text-fg-muted">—</span>
        ),
    },
    {
      key: "do",
      header: "",
      cell: (line) => {
        const { order } = line;
        if (!order) return null;
        const orderId = placed[order.client_order_id];
        if (orderId) {
          return (
            <Link href={`/trade?order=${orderId}` as Route} className="font-medium text-accent-text hover:underline">
              Sent. See the order
            </Link>
          );
        }
        return (
          <Button size="sm" disabled={old || checking} onClick={() => onReview(order)}>
            Review order
          </Button>
        );
      },
    },
  ];
  return (
    <Card
      title="Proposed orders"
      flush
      aside={
        <>
          {data.simulated ? <SimulatedBadge /> : null}
          <Freshness asOf={data.as_of} staleAfterMs={PROPOSAL_GOOD_FOR_MS} />
        </>
      }
    >
      {old ? (
        <p role="status" className="border-b border-line bg-warning-soft px-4 py-2 text-sm text-warning">
          This proposal is more than two minutes old. Choose “Show the orders” again before you order from it.
        </p>
      ) : null}
      <DataList caption="Proposed orders" columns={columns} rows={data.lines} rowKey={(line) => line.instrument_id} />
      <SharingNotice text={data.sharing_notice} className="px-4 pt-3" />
      <p className="border-t border-line px-4 py-3 text-xs text-fg-muted">
        Spread over {formatMoney(data.capital)}; <span className="num">{formatPercent(data.unallocated_pct)}</span> stays unallocated. Sales come first.
        Quantities are rounded towards trading less. The amount under a quantity is the highest value the risk check allows for, so it can be above
        the amount wanted. Risk checks every order again when you place it.
      </p>
    </Card>
  );
}

function Worth({ percent, value }: { percent: string; value: Schemas["Money"] }) {
  return (
    <span className="flex flex-col">
      <span>{formatPercent(percent)}</span>
      <MoneyText value={value} className="text-xs text-fg-muted" />
    </span>
  );
}
