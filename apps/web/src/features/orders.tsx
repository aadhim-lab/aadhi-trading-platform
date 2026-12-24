"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { SelectField, TextField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { OPEN_ORDER_STATES, ORDER_STATE, ORDER_TYPE, SIDE, reasonText } from "@/lib/copy";
import { formatDateTime, formatQuantity, isMultipleOf, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useCancelOrder, useInstrument, useMe, useOrder, useOrderHistory, useReplaceOrder } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { ORDER_TONE } from "./home";
import { InstrumentName } from "./instrument-name";
import { OrderNotes } from "./journal";
import { OrderBooks } from "./order-books";
import { Charges, OrderTerms } from "./order-ticket";
import { RefusedBecause } from "./risk-checks";

type Order = Schemas["Order"];
type OrderState = Schemas["OrderState"];

const CHANGEABLE: ReadonlySet<OrderState> = new Set(["ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED"]);

function StateBadge({ state }: { state: OrderState }) {
  return <Badge tone={ORDER_TONE[state] ?? "neutral"}>{ORDER_STATE[state]}</Badge>;
}

/** The orders of an account, or only those one bot placed. */
export function OrdersCard({ accountId, botId, onOpen }: { accountId: string; botId?: string; onOpen: (orderId: string) => void }) {
  const [state, setState] = useState<OrderState | "">("");
  const orders = useOrderHistory(accountId, state, botId);
  const rows = orders.data?.pages.flatMap((page) => page.items) ?? [];
  const columns: ReadonlyArray<Column<Order>> = [
    {
      key: "instrument",
      header: "Instrument",
      primary: true,
      cell: (order) => (
        <>
          <InstrumentName id={order.intent.instrument_id} />
          <SharingNotice text={order.sharing_notice} className="mt-1 font-normal" />
        </>
      ),
    },
    { key: "order", header: "Order", cell: (order) => `${SIDE[order.intent.side]}, ${ORDER_TYPE[order.intent.type].toLowerCase()}` },
    {
      key: "filled",
      header: "Filled",
      numeric: true,
      cell: (order) => `${formatQuantity(order.filled_quantity)} of ${formatQuantity(order.intent.quantity)}`,
    },
    {
      key: "price",
      header: "Average price",
      numeric: true,
      cell: (order) => (order.average_fill_price ? <MoneyText value={order.average_fill_price} /> : <span className="text-fg-muted">None yet</span>),
    },
    { key: "state", header: "Status", cell: (order) => <StateBadge state={order.state} /> },
    { key: "created", header: "Placed", cell: (order) => <span className="num">{formatDateTime(order.created_at)}</span> },
    {
      key: "open",
      header: "Details",
      cell: (order) => (
        <Button size="sm" onClick={() => onOpen(order.order_id)}>
          Details
        </Button>
      ),
    },
  ];
  return (
    <Card title="Orders" flush aside={<SimulatedBadge />}>
      <div className="border-b border-line p-4">
        <div className="sm:max-w-xs">
          <SelectField label="Show" value={state} onChange={(event) => setState(event.target.value as OrderState | "")}>
            <option value="">All orders</option>
            {Object.entries(ORDER_STATE).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </SelectField>
        </div>
      </div>
      {orders.isPending ? (
        <Loading label="Loading orders" />
      ) : orders.isError ? (
        <Failure error={orders.error} onRetry={() => void orders.refetch()} what="orders" />
      ) : rows.length === 0 ? (
        <Empty title={state ? "No orders with this status" : "No orders yet"}>
          Every order appears here, including the ones that were refused.
        </Empty>
      ) : (
        <DataList caption="Orders" columns={columns} rows={rows} rowKey={(order) => order.order_id} />
      )}
      {orders.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={orders.isFetchingNextPage} onClick={() => void orders.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

/** One order, followed live while it is open. `onOpen` moves to the order that replaced it. */
export function OrderDialog({
  orderId,
  onOpen,
  onClose,
}: {
  orderId: string | null;
  onOpen: (orderId: string) => void;
  onClose: () => void;
}) {
  return (
    <Dialog open={orderId !== null} onClose={onClose} title="Order">
      {orderId ? <OrderDetail key={orderId} orderId={orderId} onOpen={onOpen} /> : null}
    </Dialog>
  );
}

const STATE_NOTE: Partial<Record<OrderState, string>> = {
  UNKNOWN:
    "The venue did not confirm this order. It is being checked with the venue and is never sent a second time. No order that adds exposure is accepted until this is settled.",
  CANCEL_PENDING: "Cancelling. The order can still fill until the venue confirms.",
  REPLACE_PENDING: "The change is being made.",
};

function OrderDetail({ orderId, onOpen }: { orderId: string; onOpen: (orderId: string) => void }) {
  const query = useOrder(orderId);
  const roles = useMe().data?.membership.roles ?? [];
  const cancel = useCancelOrder();
  const cancelKey = useIdempotencyKey();
  const [step, setStep] = useState<"view" | "cancel" | "change">("view");

  if (query.isPending) return <Loading rows={5} label="Loading the order" />;
  // A figure read earlier is not shown as current once reading fails.
  if (query.isError) return <Failure error={query.error} onRetry={() => void query.refetch()} what="this order" />;
  const order = query.data;
  const open = OPEN_ORDER_STATES.has(order.state);
  const mayAct = canTrade(roles);
  const reasons = (order.reason_codes ?? []).filter((code) => code !== "OK");
  const fills = order.fills ?? [];

  if (step === "change" && CHANGEABLE.has(order.state)) {
    return <ChangeOrder order={order} onBack={() => setStep("view")} onChanged={onOpen} />;
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2" role="status">
        <StateBadge state={order.state} />
        {order.simulated ? <SimulatedBadge /> : null}
        {reasons.length > 0 && order.state !== "RISK_REJECTED" ? <span className="text-sm">{reasons.map(reasonText).join(", ")}</span> : null}
      </div>
      {STATE_NOTE[order.state] ? <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">{STATE_NOTE[order.state]}</p> : null}
      {order.state === "RISK_REJECTED" ? <RefusedBecause order={order} /> : null}
      <OrderTerms terms={order.intent} />
      <SharingNotice text={order.sharing_notice} />
      <dl className="grid grid-cols-3 gap-3 border-t border-line pt-3 text-sm">
        <Figure label="Filled">{formatQuantity(order.filled_quantity)}</Figure>
        <Figure label="Still open">{formatQuantity(order.remaining_quantity)}</Figure>
        <Figure label="Average price">{order.average_fill_price ? <MoneyText value={order.average_fill_price} /> : "None yet"}</Figure>
      </dl>
      {fills.length > 0 ? (
        <section aria-label="Fills" className="space-y-2 border-t border-line pt-3">
          <h3 className="text-sm font-semibold">Fills</h3>
          <ul className="divide-y divide-line">
            {fills.map((fill) => (
              <li key={fill.fill_id} className="space-y-1.5 py-2 text-sm first:pt-0 last:pb-0">
                <p className="flex flex-wrap justify-between gap-2">
                  <span className="num font-medium">
                    {formatQuantity(fill.quantity)} at <MoneyText value={fill.price} />
                  </span>
                  <span className="num text-xs text-fg-muted">{formatDateTime(fill.executed_at)}</span>
                </p>
                <p className="text-xs text-fg-muted">
                  Execution ID <span className="num break-all">{fill.venue_execution_id}</span>
                </p>
                <Charges costs={fill.fees} label="Charges in total" />
                {/* The order says it for all of its fills. A fill says it only when its order does not. */}
                <SharingNotice text={order.sharing_notice ? null : fill.sharing_notice} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <p className="text-xs text-fg-muted">
        Placed <span className="num">{formatDateTime(order.created_at)}</span>, last changed{" "}
        <span className="num">{formatDateTime(order.updated_at)}</span>. Reference <span className="num break-all">{order.order_id}</span>
      </p>
      {order.intent.decision_id ? (
        <Link href={`/decisions/${order.intent.decision_id}`} className="inline-block text-sm font-medium text-accent-text hover:underline">
          See the signed decision record
        </Link>
      ) : null}
      {open ? null : <OrderBooks order={order} />}
      <OrderNotes accountId={order.account_id} subject={{ order_id: order.order_id, instrument_id: order.intent.instrument_id }} />
      <FormError error={cancel.error} />
      {step === "cancel" && open ? (
        <div className="space-y-3 rounded-lg border border-line p-3">
          <p className="text-sm">
            Ask the venue to cancel what is still open? Anything that has already filled stays filled.
          </p>
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button onClick={() => setStep("view")}>Keep the order</Button>
            <Button
              variant="danger"
              busy={cancel.isPending}
              onClick={() =>
                cancel.mutate(
                  { orderId, key: cancelKey.keyFor({ cancel: orderId }) },
                  {
                    onSuccess() {
                      setStep("view");
                    },
                  },
                )
              }
            >
              Cancel this order
            </Button>
          </div>
        </div>
      ) : cancel.isSuccess && open ? (
        <p role="status" className="text-sm font-medium">
          Cancel requested. This shows as cancelled once the venue confirms.
        </p>
      ) : mayAct && open ? (
        <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
          {CHANGEABLE.has(order.state) ? <Button onClick={() => setStep("change")}>Change</Button> : null}
          {order.state === "CANCEL_PENDING" ? null : <Button onClick={() => setStep("cancel")}>Cancel order</Button>}
        </div>
      ) : null}
    </div>
  );
}

function Figure({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-fg-muted">{label}</dt>
      <dd className="num mt-0.5 font-medium">{children}</dd>
    </div>
  );
}

function ChangeOrder({ order, onBack, onChanged }: { order: Order; onBack: () => void; onChanged: (orderId: string) => void }) {
  const { intent } = order;
  const rules = useInstrument(intent.instrument_id).data;
  const replace = useReplaceOrder();
  const { keyFor } = useIdempotencyKey();
  const [quantity, setQuantity] = useState(intent.quantity);
  const [limitPrice, setLimitPrice] = useState(intent.limit_price ?? "");
  const [stopPrice, setStopPrice] = useState(intent.stop_price ?? "");

  const errorOf = (text: string, step: string | undefined): string | undefined => {
    const value = plainDecimal(text);
    if (!isPositiveDecimal(value)) return "Enter a number above zero.";
    return step && !isMultipleOf(value, step) ? `Must be a multiple of ${formatQuantity(step)}.` : undefined;
  };
  const quantityError = errorOf(quantity, rules?.lot_size);
  const limitError = intent.limit_price ? errorOf(limitPrice, rules?.tick_size) : undefined;
  const stopError = intent.stop_price ? errorOf(stopPrice, rules?.tick_size) : undefined;
  // Only what differs is sent; the rest of the order stays as it is.
  const body: Schemas["OrderReplace"] = {
    ...(plainDecimal(quantity) !== intent.quantity ? { quantity: plainDecimal(quantity) } : {}),
    ...(intent.limit_price && plainDecimal(limitPrice) !== intent.limit_price ? { limit_price: plainDecimal(limitPrice) } : {}),
    ...(intent.stop_price && plainDecimal(stopPrice) !== intent.stop_price ? { stop_price: plainDecimal(stopPrice) } : {}),
  };
  const valid = !quantityError && !limitError && !stopError && Object.keys(body).length > 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!valid) return;
    replace.mutate({ orderId: order.order_id, body, key: keyFor(body) }, { onSuccess: (next) => onChanged(next.order_id) });
  }

  return (
    <form onSubmit={submit} className="space-y-4" noValidate>
      <p className="text-sm text-fg-muted">
        The old order is cancelled and a new one takes its place, after a new risk check. If the new terms would be refused, the
        order stays as it is.
      </p>
      <TextField
        label="Total quantity"
        hint={`Includes the ${formatQuantity(order.filled_quantity)} already filled.`}
        inputMode="decimal"
        value={quantity}
        error={quantityError}
        onChange={(event) => setQuantity(event.target.value)}
      />
      {intent.stop_price ? (
        <TextField label="Stop price" inputMode="decimal" value={stopPrice} error={stopError} onChange={(event) => setStopPrice(event.target.value)} />
      ) : null}
      {intent.limit_price ? (
        <TextField label="Limit price" inputMode="decimal" value={limitPrice} error={limitError} onChange={(event) => setLimitPrice(event.target.value)} />
      ) : null}
      <FormError error={replace.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onBack}>Back</Button>
        <Button type="submit" variant="primary" busy={replace.isPending} disabled={!valid}>
          Change order
        </Button>
      </div>
    </form>
  );
}
