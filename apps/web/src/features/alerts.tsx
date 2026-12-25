"use client";

import type { Schemas } from "@aadhi/contracts";
import { Bell } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import {
  useAccountNotices,
  useAccounts,
  useAcknowledgeAccountNotice,
  useAcknowledgeAlert,
  useAcknowledgeNotice,
  useAlertCount,
  useAlerts,
  usePriceNotices,
} from "@/lib/queries";

type Alert = Schemas["Alert"];
type Notice = Schemas["PriceNotice"];
type AccountNotice = Schemas["AccountNotice"];

const SEVERITY: Record<Alert["severity"], { text: string; tone: Tone }> = {
  CRITICAL: { text: "Urgent", tone: "negative" },
  WARNING: { text: "Warning", tone: "warning" },
};

/** The bell in the header. Without an answer it shows no number, never a zero. */
export function AlertBell() {
  const count = useAlertCount();
  const waiting = count.isError ? undefined : count.data;
  return (
    <Link
      href="/alerts"
      aria-label={waiting ? `${copy.alerts}, ${waiting} not seen yet` : copy.alerts}
      className="relative inline-flex size-11 shrink-0 items-center justify-center rounded-lg text-fg-muted hover:bg-muted hover:text-fg sm:size-9"
    >
      <Bell aria-hidden="true" className="size-4.5" />
      {waiting ? (
        <span aria-hidden="true" className="num absolute top-0 right-0 min-w-4 rounded-full bg-negative-solid px-1 text-center text-[0.625rem] leading-4 font-semibold text-white">
          {waiting > 99 ? "99+" : waiting}
        </span>
      ) : null}
    </Link>
  );
}

/** Where to look into an alert, and what that place is called. */
function placeOf(alert: Alert): { href: Route; label: string } {
  if (alert.subject_type === "ORDER") return { href: `/trade?order=${alert.subject_id}` as Route, label: "See the order" };
  return { href: "/risk", label: alert.subject_type === "HALT" ? "See the stop" : "See risk checks" };
}

export function AlertsScreen() {
  const [status, setStatus] = useState<Alert["status"] | "">("OPEN");
  const alerts = useAlerts(status);
  const rows = alerts.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <>
      <PageHeader title={copy.alerts}>
        <span>What needs a person: a loss limit reached, trading stopped, orders with an unknown outcome, refused orders and prices that were too old. Prices you asked to watch are here too.</span>
      </PageHeader>
      <Card flush>
        <div className="border-b border-line p-4">
          <div className="sm:max-w-xs">
            <SelectField label="Show" value={status} onChange={(event) => setStatus(event.target.value as Alert["status"] | "")}>
              <option value="OPEN">Open</option>
              <option value="RESOLVED">Closed</option>
              <option value="">All</option>
            </SelectField>
          </div>
        </div>
        {alerts.isPending ? (
          <Loading label="Loading alerts" />
        ) : alerts.isError ? (
          <Failure error={alerts.error} onRetry={() => void alerts.refetch()} what="alerts" />
        ) : rows.length === 0 ? (
          <Empty title={status === "OPEN" ? "No open alerts about trading" : "No alerts about trading here"} />
        ) : (
          <ul aria-label={copy.alerts} className="divide-y divide-line">
            {rows.map((alert) => (
              <AlertRow key={alert.alert_id} alert={alert} />
            ))}
          </ul>
        )}
        {alerts.hasNextPage ? (
          <div className="flex justify-center border-t border-line p-3">
            <Button size="sm" busy={alerts.isFetchingNextPage} onClick={() => void alerts.fetchNextPage()}>
              Show more
            </Button>
          </div>
        ) : null}
      </Card>
      <AccountNoticesCard status={status} />
      <NoticesCard status={status} />
    </>
  );
}

/** What needs attention about an account. The server words each one, so a kind that is new to this app still reads well. */
function AccountNoticesCard({ status }: { status: Alert["status"] | "" }) {
  const notices = useAccountNotices(status);
  const accounts = useAccounts();
  const rows = notices.data?.pages.flatMap((page) => page.items) ?? [];
  if (!notices.isError && rows.length === 0) return null;
  return (
    <Card title="About your accounts" className="mt-4" flush>
      {notices.isError ? (
        <Failure error={notices.error} onRetry={() => void notices.refetch()} what="account notices" />
      ) : (
        <ul aria-label="Account notices" className="divide-y divide-line">
          {rows.map((notice) => (
            <AccountNoticeRow key={notice.notice_id} notice={notice} account={accounts.data?.find((item) => item.account_id === notice.account_id)?.name} />
          ))}
        </ul>
      )}
      {notices.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={notices.isFetchingNextPage} onClick={() => void notices.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

function AccountNoticeRow({ notice, account }: { notice: AccountNotice; account: string | undefined }) {
  const acknowledge = useAcknowledgeAccountNotice();
  const { keyFor } = useIdempotencyKey();
  const open = notice.status === "OPEN";
  return (
    <li className="space-y-2 p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={open ? "warning" : "neutral"}>{open ? "Still open" : "Closed"}</Badge>
        <h3 className="font-semibold">{notice.title}</h3>
        {notice.simulated ? <SimulatedBadge /> : null}
      </div>
      {account ? <p className="break-words text-fg-muted">{account}</p> : null}
      <p className="break-words">{notice.detail}</p>
      <p className="text-xs text-fg-muted">
        <span className="num">{formatDateTime(notice.first_at)}</span>
        {notice.acknowledged_at ? ". Seen " : ""}
        {notice.acknowledged_at ? <span className="num">{formatDateTime(notice.acknowledged_at)}</span> : null}
        {notice.acknowledged_at && open ? ". It stays here until it ends" : ""}
        {notice.resolved_at ? ". Closed " : ""}
        {notice.resolved_at ? <span className="num">{formatDateTime(notice.resolved_at)}</span> : null}
      </p>
      <FormError error={acknowledge.error} />
      <div className="flex flex-wrap gap-2">
        <Link href={notice.kind === "BOT_STOPPED" ? "/bots" : "/risk"} className={buttonClass("secondary", "sm")}>
          {notice.kind === "BOT_STOPPED" ? "See the bots" : "See the limits"}
        </Link>
        {open && !notice.acknowledged_at ? (
          <Button
            size="sm"
            busy={acknowledge.isPending}
            aria-label={`Mark as seen: ${notice.title}`}
            onClick={() => acknowledge.mutate({ noticeId: notice.notice_id, key: keyFor(notice.notice_id) })}
          >
            Mark as seen
          </Button>
        ) : null}
      </div>
    </li>
  );
}

/** Reached price alerts, which only the person who set them sees. */
function NoticesCard({ status }: { status: Alert["status"] | "" }) {
  const notices = usePriceNotices(status);
  const rows = notices.data?.pages.flatMap((page) => page.items) ?? [];
  if (!notices.isError && rows.length === 0) return null;
  return (
    <Card title="Prices you asked to watch" className="mt-4" flush>
      {notices.isError ? (
        <Failure error={notices.error} onRetry={() => void notices.refetch()} what="reached prices" />
      ) : (
        <ul aria-label="Reached prices" className="divide-y divide-line">
          {rows.map((notice) => (
            <NoticeRow key={notice.notice_id} notice={notice} />
          ))}
        </ul>
      )}
      {notices.hasNextPage ? (
        <div className="flex justify-center border-t border-line p-3">
          <Button size="sm" busy={notices.isFetchingNextPage} onClick={() => void notices.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </Card>
  );
}

function NoticeRow({ notice }: { notice: Notice }) {
  const acknowledge = useAcknowledgeNotice();
  const { keyFor } = useIdempotencyKey();
  const open = notice.status === "OPEN";
  return (
    <li className="space-y-2 p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={open ? "accent" : "neutral"}>{open ? "Reached" : "Closed"}</Badge>
        <h3 className="font-semibold">{notice.title}</h3>
        {notice.simulated ? <SimulatedBadge /> : null}
      </div>
      <p className="break-words">{notice.detail}</p>
      <p className="text-xs text-fg-muted">
        <span className="num">{formatDateTime(notice.last_at)}</span>
        {notice.occurrences > 1 ? `, ${notice.occurrences} times` : ""}
        {notice.acknowledged_at ? ". Seen " : ""}
        {notice.acknowledged_at ? <span className="num">{formatDateTime(notice.acknowledged_at)}</span> : null}
      </p>
      <FormError error={acknowledge.error} />
      <div className="flex flex-wrap gap-2">
        <Link href={`/markets/${notice.instrument_id}`} className={buttonClass("secondary", "sm")}>
          See the instrument
        </Link>
        {open ? (
          <Button
            size="sm"
            busy={acknowledge.isPending}
            aria-label={`Mark as seen: ${notice.title}`}
            onClick={() => acknowledge.mutate({ noticeId: notice.notice_id, key: keyFor(notice.notice_id) })}
          >
            Mark as seen
          </Button>
        ) : null}
      </div>
    </li>
  );
}

function AlertRow({ alert }: { alert: Alert }) {
  const acknowledge = useAcknowledgeAlert();
  const { keyFor } = useIdempotencyKey();
  const place = placeOf(alert);
  const open = alert.status === "OPEN";
  return (
    <li className="space-y-2 p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={open ? SEVERITY[alert.severity].tone : "neutral"}>{open ? SEVERITY[alert.severity].text : "Closed"}</Badge>
        <h2 className="font-semibold">{alert.title}</h2>
        {alert.simulated ? <SimulatedBadge /> : null}
      </div>
      <p>{alert.detail}</p>
      <p className="text-xs text-fg-muted">
        <span className="num">{formatDateTime(alert.last_at)}</span>
        {alert.occurrences > 1 ? `, ${alert.occurrences} times since ` : ""}
        {alert.occurrences > 1 ? <span className="num">{formatDateTime(alert.first_at)}</span> : null}
        {alert.acknowledged_at ? ". Seen " : ""}
        {alert.acknowledged_at ? <span className="num">{formatDateTime(alert.acknowledged_at)}</span> : null}
        {alert.resolved_at ? ". Closed " : ""}
        {alert.resolved_at ? <span className="num">{formatDateTime(alert.resolved_at)}</span> : null}
      </p>
      <FormError error={acknowledge.error} />
      <div className="flex flex-wrap gap-2">
        <Link href={place.href} className={buttonClass("secondary", "sm")}>
          {place.label}
        </Link>
        {open && !alert.acknowledged_at ? (
          <Button
            size="sm"
            busy={acknowledge.isPending}
            aria-label={`Mark as seen: ${alert.title}`}
            onClick={() => acknowledge.mutate({ alertId: alert.alert_id, key: keyFor(alert.alert_id) })}
          >
            Mark as seen
          </Button>
        ) : null}
      </div>
    </li>
  );
}
