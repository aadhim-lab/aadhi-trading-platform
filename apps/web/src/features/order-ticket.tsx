"use client";

import type { Schemas } from "@aadhi/contracts";
import { useDeferredValue, useState, type FormEvent, type ReactNode } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { SelectField, TextField } from "@/components/ui/field";
import { Freshness, MoneyText, useNow } from "@/components/ui/money";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { FormError } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { cn } from "@/lib/cn";
import { COST_COMPONENT, ORDER_TYPE, ORDER_TYPE_HELP, SIDE, TIME_IN_FORCE, reasonText } from "@/lib/copy";
import { formatQuantity, isMultipleOf, isPositiveDecimal, plainDecimal, priced } from "@/lib/format";
import { useFindOrder, useInstrument, PRICED_VENUE, useInstruments, usePreviewOrder, useQuotes, useSubmitOrder } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";
import { FailedChecks } from "./risk-checks";

type Account = Schemas["Account"];
type OrderRequest = Schemas["OrderRequest"];
type OrderType = Schemas["OrderType"];
type Preview = Schemas["OrderPreview"];

/** After this long the preview must be read again before the order can be placed. */
const PREVIEW_GOOD_FOR_MS = 30_000;

const hasLimit = (type: OrderType) => type === "LIMIT" || type === "STOP_LIMIT";
const hasStop = (type: OrderType) => type === "STOP" || type === "STOP_LIMIT";

/**
 * Whether a failed request may still have placed the order. A lost connection, a server
 * error or a conflict says nothing about what happened; any other refusal is final.
 */
function outcomeUnknown(error: unknown): boolean {
  return !isProblem(error) || error.status >= 500 || error.status === 408 || error.status === 409;
}

interface Review {
  request: OrderRequest;
  preview: Preview;
  at: number;
}

/**
 * The one way an order leaves this app: preview, a person's confirmation, then the order
 * under its own ID. When no answer comes back it is looked up, never entered again.
 */
export function useOrderReview({ account, onPlaced, onRefused }: { account: Account; onPlaced: (orderId: string, request: OrderRequest) => void; onRefused?: () => void }) {
  const [review, setReview] = useState<Review | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<OrderRequest | null>(null);
  const preview = usePreviewOrder();
  const submit = useSubmitOrder();

  function look(request: OrderRequest) {
    preview.mutate(request, {
      onSuccess: (data) => setReview({ request, preview: data, at: Date.now() }),
    });
  }

  function finished(orderId: string, request: OrderRequest) {
    submit.reset();
    setReview(null);
    setUnconfirmed(null);
    onPlaced(orderId, request);
  }

  function place(request: OrderRequest) {
    submit.mutate(request, {
      onSuccess: (order) => finished(order.order_id, request),
      onError(error) {
        setReview(null);
        if (outcomeUnknown(error)) {
          setUnconfirmed(request);
        } else {
          // Refused outright: no order exists, so trying again is a new order.
          setUnconfirmed(null);
          onRefused?.();
        }
      },
    });
  }

  return {
    start(request: OrderRequest) {
      submit.reset();
      look(request);
    },
    checking: preview.isPending && !review,
    error: review ? null : (preview.error ?? submit.error),
    /** Shown in place of everything else until it is known whether the order exists. */
    unconfirmed: unconfirmed ? (
      <Unconfirmed
        request={unconfirmed}
        sending={submit.isPending}
        onFound={(orderId) => finished(orderId, unconfirmed)}
        onSendAgain={() => place(unconfirmed)}
      />
    ) : null,
    dialog: (
      <Dialog open={review !== null} onClose={() => setReview(null)} title="Review your order">
        {review ? (
          <ReviewOrder
            review={review}
            account={account}
            checking={preview.isPending}
            sending={submit.isPending}
            error={preview.error}
            onCheckAgain={() => look(review.request)}
            onPlace={() => place(review.request)}
            onBack={() => setReview(null)}
          />
        ) : null}
      </Dialog>
    ),
  };
}

export function OrderTicket({
  account,
  initialInstrument,
  onOpenOrder,
}: {
  account: Account;
  initialInstrument: string | null;
  onOpenOrder: (orderId: string) => void;
}) {
  const [instrumentId, setInstrumentId] = useState(initialInstrument);
  const [side, setSide] = useState<Schemas["Side"]>("BUY");
  const [type, setType] = useState<OrderType>("LIMIT");
  const [quantity, setQuantity] = useState("");
  const [limitPrice, setLimitPrice] = useState("");
  const [stopPrice, setStopPrice] = useState("");
  const [timeInForce, setTimeInForce] = useState<Schemas["TimeInForce"]>("DAY");

  const instrument = useInstrument(instrumentId ?? "");
  const rules = instrumentId ? instrument.data : undefined;
  // One ID per order the person means to place. Sending the same terms again keeps the ID,
  // so the order manager can only find the first order, never make a second.
  const { keyFor, reset } = useIdempotencyKey();
  const order = useOrderReview({
    account,
    onPlaced(orderId) {
      reset();
      setQuantity("");
      onOpenOrder(orderId);
    },
    onRefused: reset,
  });

  const problemOf = (text: string, step: string | undefined, unit: string): string | undefined => {
    const value = plainDecimal(text);
    if (value === "") return undefined;
    if (!isPositiveDecimal(value)) return "Enter a number above zero.";
    if (step && !isMultipleOf(value, step)) return `Must be a multiple of ${formatQuantity(step)}${unit}.`;
    return undefined;
  };
  const quantityError = problemOf(quantity, rules?.lot_size, "");
  const priceUnit = rules ? ` ${rules.quote_currency}` : "";
  const limitError = hasLimit(type) ? problemOf(limitPrice, rules?.tick_size, priceUnit) : undefined;
  const stopError = hasStop(type) ? problemOf(stopPrice, rules?.tick_size, priceUnit) : undefined;
  const ready =
    instrumentId !== null &&
    plainDecimal(quantity) !== "" &&
    (!hasLimit(type) || plainDecimal(limitPrice) !== "") &&
    (!hasStop(type) || plainDecimal(stopPrice) !== "") &&
    !quantityError &&
    !limitError &&
    !stopError;

  function openReview(event: FormEvent) {
    event.preventDefault();
    if (!ready || !instrumentId) return;
    // Numbers are sent as the exact text typed, never as a JavaScript number.
    const terms = {
      account_id: account.account_id,
      instrument_id: instrumentId,
      side,
      type,
      quantity: plainDecimal(quantity),
      ...(hasLimit(type) ? { limit_price: plainDecimal(limitPrice) } : {}),
      ...(hasStop(type) ? { stop_price: plainDecimal(stopPrice) } : {}),
      time_in_force: timeInForce,
    };
    order.start({ ...terms, client_order_id: keyFor(terms) });
  }

  if (order.unconfirmed) return order.unconfirmed;

  return (
    <>
      <form onSubmit={openReview} className="space-y-4" noValidate>
        {instrumentId ? (
          <ChosenInstrument id={instrumentId} onChange={() => setInstrumentId(null)} />
        ) : (
          <InstrumentPicker onPick={setInstrumentId} />
        )}
        <fieldset>
          <legend className="mb-1 text-sm font-medium">Side</legend>
          <div className="grid grid-cols-2 gap-2">
            {(["BUY", "SELL"] as const).map((value) => (
              <label
                key={value}
                className={cn(
                  "flex min-h-11 cursor-pointer items-center justify-center rounded-lg border text-sm font-semibold sm:min-h-10",
                  "has-focus-visible:outline-2 has-focus-visible:outline-accent-text",
                  side === value ? "border-accent bg-accent-soft text-accent-text" : "border-line-strong text-fg-muted hover:bg-muted",
                )}
              >
                <input type="radio" name="side" className="sr-only" checked={side === value} onChange={() => setSide(value)} />
                {SIDE[value]}
              </label>
            ))}
          </div>
        </fieldset>
        <SelectField
          label="Order type"
          hint={ORDER_TYPE_HELP[type]}
          value={type}
          onChange={(event) => setType(event.target.value as OrderType)}
        >
          {Object.entries(ORDER_TYPE).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </SelectField>
        <TextField
          label="Quantity"
          inputMode="decimal"
          autoComplete="off"
          value={quantity}
          error={quantityError}
          hint={rules ? `Lot size ${formatQuantity(rules.lot_size)}` : undefined}
          onChange={(event) => setQuantity(event.target.value)}
        />
        {hasStop(type) ? (
          <TextField
            label={`Stop price${rules ? ` (${rules.quote_currency})` : ""}`}
            inputMode="decimal"
            autoComplete="off"
            value={stopPrice}
            error={stopError}
            onChange={(event) => setStopPrice(event.target.value)}
          />
        ) : null}
        {hasLimit(type) ? (
          <TextField
            label={`Limit price${rules ? ` (${rules.quote_currency})` : ""}`}
            inputMode="decimal"
            autoComplete="off"
            value={limitPrice}
            error={limitError}
            hint={rules ? `Tick size ${formatQuantity(rules.tick_size)}` : undefined}
            onChange={(event) => setLimitPrice(event.target.value)}
          />
        ) : null}
        <SelectField
          label="Valid for"
          value={timeInForce}
          onChange={(event) => setTimeInForce(event.target.value as Schemas["TimeInForce"])}
        >
          {Object.entries(TIME_IN_FORCE).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </SelectField>
        <FormError error={order.error} />
        <Button type="submit" variant="primary" className="w-full" busy={order.checking} disabled={!ready}>
          Review order
        </Button>
        <p className="text-xs text-fg-muted">Nothing is sent until you confirm on the next step.</p>
      </form>
      {order.dialog}
    </>
  );
}

export function InstrumentPicker({ onPick, assetClasses }: { onPick: (instrumentId: string) => void; assetClasses?: ReadonlyArray<Schemas["AssetClass"]> | undefined }) {
  const [text, setText] = useState("");
  const q = useDeferredValue(text.trim());
  const found = useInstruments({ q, assetClass: "", venue: q ? "" : PRICED_VENUE });
  const active = (found.data?.pages[0]?.items ?? []).filter((row) => row.status === "ACTIVE" && (!assetClasses || assetClasses.includes(row.asset_class)));
  // Those that have prices come first: the others cannot be traded or tested yet.
  const rows = [...active.filter((row) => row.venue === PRICED_VENUE), ...active.filter((row) => row.venue !== PRICED_VENUE)].slice(0, 6);
  return (
    <div className="space-y-2">
      <TextField
        label="Instrument"
        placeholder="Symbol, name or ISIN"
        autoComplete="off"
        maxLength={64}
        value={text}
        onChange={(event) => setText(event.target.value)}
        // Enter searches; it must not submit the order form.
        onKeyDown={(event) => {
          if (event.key === "Enter") event.preventDefault();
        }}
      />
      {found.isError ? (
        <FormError error={found.error} />
      ) : (
        <ul aria-label="Matching instruments" className="divide-y divide-line rounded-lg border border-line">
          {rows.map((row) => (
            <li key={row.instrument_id}>
              <button
                type="button"
                onClick={() => onPick(row.instrument_id)}
                className="flex min-h-11 w-full items-center justify-between gap-3 px-3 py-1.5 text-left text-sm hover:bg-muted"
              >
                <span className="min-w-0">
                  <span className="font-semibold">{row.symbol}</span> <span className="text-xs text-fg-muted">{row.venue}</span>
                  {row.name ? <span className="block truncate text-xs text-fg-muted">{row.name}</span> : null}
                </span>
              </button>
            </li>
          ))}
          {rows.length === 0 ? (
            <li className="px-3 py-2 text-sm text-fg-muted">{found.isPending ? "Searching…" : "No instrument matches."}</li>
          ) : null}
        </ul>
      )}
    </div>
  );
}

function ChosenInstrument({ id, onChange }: { id: string; onChange: () => void }) {
  const quotes = useQuotes([id]);
  const quote = priced(quotes.data?.[0]);
  return (
    <div className="space-y-2 rounded-lg border border-line p-3">
      <div className="flex items-start justify-between gap-3 text-sm">
        <InstrumentName id={id} />
        <Button size="sm" variant="ghost" onClick={onChange}>
          Change
        </Button>
      </div>
      {quote ? (
        <>
          <dl className="grid grid-cols-3 gap-2 text-sm">
            {(["bid", "ask", "last"] as const).map((name) => (
              <div key={name}>
                <dt className="text-xs text-fg-muted capitalize">{name}</dt>
                <dd className="num font-medium">{quote[name] ? formatQuantity(quote[name]) : "No price"}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            {quote.data_source === "SYNTHETIC" ? <SimulatedBadge /> : null}
            {quote.stale ? <Badge tone="warning">Out of date, orders are refused</Badge> : <Freshness asOf={quote.as_of} staleAfterMs={15_000} />}
          </div>
          <SharingNotice text={quote.sharing_notice} />
        </>
      ) : (
        <p className="text-sm text-fg-muted">
          {quotes.isPending ? "Loading the price…" : quotes.isError ? "The price could not be loaded." : "No price yet, so orders are refused."}
        </p>
      )}
    </div>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="text-fg-muted">{label}</dt>
      <dd className="text-right font-medium">{children}</dd>
    </div>
  );
}

/** The order in full, as it will be sent. */
export function OrderTerms({ terms, accountName }: { terms: OrderRequest | Schemas["OrderIntent"]; accountName?: string }) {
  const currency = useInstrument(terms.instrument_id).data?.quote_currency;
  const price = (value: string) => (
    <span className="num">
      {formatQuantity(value)} {currency}
    </span>
  );
  return (
    <dl className="space-y-1.5 text-sm">
      {accountName ? <Line label="Account">{accountName}</Line> : null}
      <Line label="Instrument">
        <InstrumentName id={terms.instrument_id} />
      </Line>
      <Line label="Side">{SIDE[terms.side]}</Line>
      <Line label="Quantity">
        <span className="num">{formatQuantity(terms.quantity)}</span>
      </Line>
      <Line label="Order type">{ORDER_TYPE[terms.type]}</Line>
      {terms.stop_price ? <Line label="Stop price">{price(terms.stop_price)}</Line> : null}
      {terms.limit_price ? <Line label="Limit price">{price(terms.limit_price)}</Line> : null}
      <Line label="Valid for">{TIME_IN_FORCE[terms.time_in_force]}</Line>
    </dl>
  );
}

/** Every named charge that is not zero, then the total. */
export function Charges({ costs, label }: { costs: Schemas["CostBreakdown"]; label: string }) {
  const { currency } = costs;
  const parts = (Object.keys(COST_COMPONENT) as Array<keyof typeof COST_COMPONENT>).flatMap((name) => {
    const amount = costs[name];
    return amount && isPositiveDecimal(amount.replace(/^-/, "")) ? [{ name, amount }] : [];
  });
  return (
    <dl className="space-y-1.5 text-sm">
      {parts.map(({ name, amount }) => (
        <Line key={name} label={COST_COMPONENT[name]}>
          <MoneyText value={{ amount, currency }} />
        </Line>
      ))}
      <Line label={label}>
        <MoneyText value={{ amount: costs.total, currency }} />
      </Line>
    </dl>
  );
}

/** What the order ties up of the account's own money, and what stays free for others. */
function OwnMoney({ margin }: { margin: NonNullable<Preview["margin"]> }) {
  return (
    <>
      <dl className="space-y-1.5 text-sm">
        <Line label="Own money this order ties up">
          <MoneyText value={margin.required_by_order} />
        </Line>
        <Line label="Own money still free after it">
          <MoneyText value={margin.left} />
        </Line>
      </dl>
      <p className="text-xs text-fg-muted">
        Worked out with this account&apos;s limit: everything held and ordered may be at most {formatQuantity(margin.max_leverage)} times what
        the account is worth. It is before charges, and this platform&apos;s own rule, not a broker&apos;s margin.
      </p>
    </>
  );
}

/** For a future or an option: the most it can lose, first, and the margin. */
function ContractFigures({ contract }: { contract: NonNullable<Preview["contract"]> }) {
  return (
    <>
      <dl className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
        <Line label="The most this order can lose">
          <MoneyText value={contract.largest_loss} />
        </Line>
      </dl>
      <p className="text-xs text-fg-muted">Before charges. This is a limit, not a forecast.</p>
      <dl className="space-y-1.5 text-sm">
        <Line label="Margin this order ties up">
          <MoneyText value={contract.margin} />
        </Line>
        <Line label="Margin in total with this order">
          <MoneyText value={contract.margin_in_total} />
        </Line>
        <Line label="Free cash before this order">
          {contract.free_cash ? <MoneyText value={contract.free_cash} /> : "Not known"}
        </Line>
      </dl>
      <p className="text-xs text-fg-muted">
        A loss can be larger than the margin.
        {contract.basis === "ASSUMED"
          ? " The margin rate is an assumption of this simulation, not that of an exchange or a broker."
          : ""}
      </p>
    </>
  );
}

/** What the order can lose or ties up. A future or an option without its figures is said to be without them. */
function MoneyAtRisk({ preview, instrumentId }: { preview: Preview; instrumentId: string }) {
  const instrument = useInstrument(instrumentId).data;
  if (preview.contract) return <ContractFigures contract={preview.contract} />;
  if (instrument?.asset_class === "FUTURE" || instrument?.asset_class === "OPTION") {
    return (
      <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
        The most this order can lose cannot be worked out now. Until it can, only an order that closes a position is taken.
      </p>
    );
  }
  return preview.margin ? <OwnMoney margin={preview.margin} /> : null;
}

function ReviewOrder({
  review,
  account,
  checking,
  sending,
  error,
  onCheckAgain,
  onPlace,
  onBack,
}: {
  review: Review;
  account: Account;
  checking: boolean;
  sending: boolean;
  error: unknown;
  onCheckAgain: () => void;
  onPlace: () => void;
  onBack: () => void;
}) {
  const { request, preview, at } = review;
  const old = useNow(1_000) - at > PREVIEW_GOOD_FOR_MS;
  const failed = preview.risk_checks.filter((check) => !check.passed);
  const passed = preview.risk_checks.length - failed.length;
  return (
    <div className="space-y-4">
      <OrderTerms terms={request} accountName={account.name} />
      <section aria-label="Estimate" className="space-y-1.5 border-t border-line pt-3">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">Estimate</h3>
          {preview.simulated ? <SimulatedBadge /> : null}
        </div>
        <dl className="text-sm">
          <Line label="Order value">
            <MoneyText value={preview.estimated_notional} />
          </Line>
        </dl>
        <Charges costs={preview.estimated_costs} label="Charges in total" />
        <MoneyAtRisk preview={preview} instrumentId={request.instrument_id} />
        <SharingNotice text={preview.sharing_notice} />
        <p className="text-xs text-fg-muted">
          {hasLimit(request.type) ? "" : "The order value is the highest the risk check allows for. "}
          Charges use the simulated venue&apos;s own rates, not your broker&apos;s. The gap between buying and selling prices is
          paid in the price itself.
        </p>
      </section>
      <section aria-label="Risk check" className="space-y-2 border-t border-line pt-3 text-sm">
        <div className="flex items-center justify-between gap-2">
          <h3 className="font-semibold">Risk check</h3>
          {preview.would_be_accepted ? <Badge tone="positive">Would be accepted</Badge> : <Badge tone="negative">Would be refused</Badge>}
        </div>
        {failed.length > 0 ? (
          <FailedChecks checks={failed} />
        ) : null}
        {!preview.would_be_accepted && failed.length === 0 ? (
          <p>{(preview.reason_codes ?? []).map(reasonText).join(", ") || "The risk service gave no reason."}</p>
        ) : null}
        <p className="text-xs text-fg-muted">{passed} checks passed. Risk checks the order again when you place it.</p>
      </section>
      {preview.quote_stale ? <p className="text-sm font-medium text-warning">The price is out of date.</p> : null}
      <FormError error={error} />
      {old ? (
        <p role="status" className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
          This estimate is more than 30 seconds old. Check it again before you place the order.
        </p>
      ) : null}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onBack} disabled={sending}>
          Back
        </Button>
        {old || !preview.would_be_accepted ? (
          <Button variant="primary" busy={checking} onClick={onCheckAgain}>
            Check again
          </Button>
        ) : (
          <Button variant="primary" busy={sending} onClick={onPlace}>
            Place simulated {SIDE[request.side].toLowerCase()} order
          </Button>
        )}
      </div>
    </div>
  );
}

/** Shown when no answer came back, so nobody has to guess whether the order exists. */
function Unconfirmed({
  request,
  sending,
  onFound,
  onSendAgain,
}: {
  request: OrderRequest;
  sending: boolean;
  onFound: (orderId: string) => void;
  onSendAgain: () => void;
}) {
  const find = useFindOrder();
  const look = () =>
    find.mutate(
      { accountId: request.account_id, clientOrderId: request.client_order_id },
      { onSuccess: (order) => (order ? onFound(order.order_id) : undefined) },
    );
  const absent = find.isSuccess && find.data === null;
  return (
    <div className="space-y-4">
      <div role="alert" className="space-y-1 rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
        <p className="font-semibold">No answer came back for this order.</p>
        <p>It may or may not have been placed. Do not enter it again. Check it first.</p>
      </div>
      <OrderTerms terms={request} />
      {absent ? (
        <p role="status" className="text-sm">
          The order manager has no record of it. You can send it again: it carries the same order ID, so it can only be placed once.
        </p>
      ) : null}
      <FormError error={find.error} />
      <div className="flex flex-col gap-2 sm:flex-row">
        <Button variant={absent ? "secondary" : "primary"} busy={find.isPending} disabled={sending} onClick={look}>
          Check this order
        </Button>
        {absent ? (
          <Button variant="primary" busy={sending} onClick={onSendAgain}>
            Send it again
          </Button>
        ) : null}
      </div>
    </div>
  );
}
