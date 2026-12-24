"use client";

import type { Schemas } from "@aadhi/contracts";
import { TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { ACCOUNT_KIND, copy } from "@/lib/copy";
import { useHalts, useMe, useRiskPolicy } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { OrderTicket } from "./order-ticket";
import { OrderDialog, OrdersCard } from "./orders";

type Account = Schemas["Account"];

export function TradeScreen({ instrumentId = null, orderId = null }: { instrumentId?: string | null; orderId?: string | null }) {
  const { account, isLoading, error, retry } = useAccount();
  const [openOrder, setOpenOrder] = useState<string | null>(orderId);

  if (isLoading) return <Loading rows={6} label="Loading your accounts" />;
  if (error) return <Failure error={error} onRetry={retry} what="your accounts" />;
  if (!account) {
    return (
      <>
        <PageHeader title={copy.trade} />
        <Card>
          <Empty
            title="You have no account yet"
            action={
              <Link href="/accounts" className={buttonClass("primary")}>
                Create a paper account
              </Link>
            }
          >
            Orders are placed from a paper account, on a simulated venue with simulated money.
          </Empty>
        </Card>
      </>
    );
  }

  return (
    <>
      <PageHeader title={copy.trade}>
        <span className="font-medium text-fg">{account.name}</span>
        <Badge>{ACCOUNT_KIND[account.kind]}</Badge>
        {account.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <div className="grid items-start gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <Card title="New order">
          {/* A ticket belongs to one account: switching account starts a new one. */}
          <TicketGate key={account.account_id} account={account}>
            <OrderTicket account={account} initialInstrument={instrumentId} onOpenOrder={setOpenOrder} />
          </TicketGate>
        </Card>
        <OrdersCard key={account.account_id} accountId={account.account_id} onOpen={setOpenOrder} />
      </div>
      <OrderDialog orderId={openOrder} onOpen={setOpenOrder} onClose={() => setOpenOrder(null)} />
    </>
  );
}

export function Notice({ children }: { children: ReactNode }) {
  return (
    <div role="status" className="flex gap-2 text-sm">
      <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />
      <div className="space-y-2">{children}</div>
    </div>
  );
}

/** Says why no order can be placed, when that is already known. The server decides either way. */
export function TicketGate({ account, children }: { account: Account; children: ReactNode }) {
  const me = useMe();
  const halts = useHalts();
  const policy = useRiskPolicy(account.account_id);

  if (account.kind !== "PAPER") {
    return <Notice>This account holds imported history, so it cannot place orders. Choose a paper account at the top of the page.</Notice>;
  }
  if (me.data && !canTrade(me.data.membership.roles)) {
    return <Notice>Your role can see orders but not place them.</Notice>;
  }
  const halt = halts.data?.find(
    (item) =>
      item.status === "ACTIVE" &&
      (item.scope === "PLATFORM" || item.scope === "TENANT" || (item.scope === "ACCOUNT" && item.scope_id === account.account_id)),
  );
  if (halt) {
    return (
      <Notice>
        <p>Trading is stopped, so new orders are refused. Reason given: {halt.reason}</p>
        <Link href="/risk" className="font-medium text-accent-text hover:underline">
          Open the Risk screen
        </Link>
      </Notice>
    );
  }
  if (policy.isSuccess && policy.data === null) {
    return (
      <Notice>
        <p>
          <span className="font-medium">No risk limits are set for this account.</span> Every order is refused until they are.
        </p>
        <Link href="/risk" className="font-medium text-accent-text hover:underline">
          Set limits on the Risk screen
        </Link>
      </Notice>
    );
  }
  return children;
}
