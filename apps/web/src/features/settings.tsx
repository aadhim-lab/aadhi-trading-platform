"use client";

import { ThemeToggle } from "@/components/shell/theme-toggle";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CheckboxField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { brand } from "@/lib/brand";
import { MODE, ROLE, copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { useMe, useProductAnalytics, useRevokeSession, useSessions, useSetProductAnalytics } from "@/lib/queries";
import { OVERSIGHT } from "@/lib/roles";
import type { Theme } from "@/lib/theme";
import { EmailAlertsCard } from "./email-alerts";
import { UsageCard } from "./usage";

export function SettingsScreen({ theme }: { theme: Theme }) {
  const roles = useMe().data?.membership.roles ?? [];
  return (
    <>
      <PageHeader title={copy.settings} />
      <div className="grid gap-4 lg:grid-cols-2">
        <ProfileCard />
        <Card title="Appearance">
          <ThemeToggle initial={theme} />
        </Card>
        <SessionsCard />
        <EmailAlertsCard />
        <ScreenCountingCard />
        {roles.some((role) => OVERSIGHT.includes(role)) ? <UsageCard /> : null}
        <Card title="About">
          <p className="text-sm leading-relaxed text-fg-muted">{brand.legalNotice}</p>
        </Card>
      </div>
    </>
  );
}

function ProfileCard() {
  const me = useMe();
  return (
    <Card title="You">
      {me.isPending ? (
        <Loading label="Loading your profile" />
      ) : me.isError ? (
        <Failure error={me.error} onRetry={() => void me.refetch()} what="your profile" />
      ) : (
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-3 text-sm">
          <dt className="text-fg-muted">Name</dt>
          <dd>{me.data.user.display_name}</dd>
          {me.data.user.email ? (
            <>
              <dt className="text-fg-muted">Email</dt>
              <dd className="break-all">{me.data.user.email}</dd>
            </>
          ) : null}
          <dt className="text-fg-muted">Workspace</dt>
          <dd>{me.data.tenant.name}</dd>
          <dt className="text-fg-muted">Roles</dt>
          <dd className="flex flex-wrap gap-1">
            {me.data.membership.roles.map((role) => (
              <Badge key={role}>{ROLE[role]}</Badge>
            ))}
          </dd>
          <dt className="text-fg-muted">Two-step sign-in</dt>
          <dd>
            <Badge tone={me.data.user.mfa_enrolled ? "positive" : "warning"}>
              {me.data.user.mfa_enrolled ? "On" : "Not set up"}
            </Badge>
          </dd>
          <dt className="text-fg-muted">Highest mode allowed</dt>
          <dd>{MODE[me.data.mode_ceiling]}</dd>
          <dt className="text-fg-muted">Live trading</dt>
          <dd>
            <Badge tone="simulated">{me.data.live_trading_enabled ? "On" : copy.liveOff}</Badge>
          </dd>
        </dl>
      )}
    </Card>
  );
}

function SessionsCard() {
  const sessions = useSessions();
  const revoke = useRevokeSession();
  const { keyFor } = useIdempotencyKey();
  return (
    <Card title="Signed-in devices">
      {sessions.isPending ? (
        <Loading label="Loading devices" />
      ) : sessions.isError ? (
        <Failure error={sessions.error} onRetry={() => void sessions.refetch()} what="your devices" />
      ) : sessions.data.length === 0 ? (
        <Empty title="No devices" />
      ) : (
        <ul className="divide-y divide-line">
          {sessions.data.map((session) => (
            <li key={session.session_id} className="flex items-center justify-between gap-3 py-3 text-sm first:pt-0 last:pb-0">
              <span className="min-w-0">
                <span className="flex flex-wrap items-center gap-2 font-medium">
                  {session.device_name ?? "Unnamed device"}
                  {session.current ? <Badge tone="accent">This device</Badge> : null}
                </span>
                <span className="num block text-xs text-fg-muted">Last used {formatDateTime(session.last_used_at)}</span>
              </span>
              {session.current ? null : (
                <Button
                  size="sm"
                  busy={revoke.isPending && revoke.variables?.sessionId === session.session_id}
                  onClick={() =>
                    revoke.mutate({ sessionId: session.session_id, key: keyFor({ revoke: session.session_id }) })
                  }
                  aria-label={`Sign out ${session.device_name ?? "unnamed device"}`}
                >
                  {copy.signOut}
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {revoke.error ? (
        <div className="mt-3">
          <FormError error={revoke.error} />
        </div>
      ) : null}
    </Card>
  );
}

/** Off until the person turns it on here. Nothing else in the app asks for it. */
function ScreenCountingCard() {
  const choice = useProductAnalytics();
  const save = useSetProductAnalytics();
  const { keyFor, reset } = useIdempotencyKey();
  return (
    <Card title="Help improve the product">
      {choice.isPending ? (
        <Loading label="Loading your choice" />
      ) : choice.isError ? (
        <Failure error={choice.error} onRetry={() => void choice.refetch()} what="your choice" />
      ) : (
        <div className="space-y-3">
          <p className="text-sm text-fg-muted">{choice.data.notice}</p>
          <CheckboxField
            label="Count which screens I open"
            checked={choice.data.allowed}
            disabled={save.isPending}
            onChange={(event) => {
              const body = { allowed: event.target.checked, notice_version: choice.data.notice_version };
              save.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
            }}
          />
          {isProblem(save.error, "CONFLICT") ? (
            <p role="alert" className="text-sm text-warning">
              This notice has changed, so your choice was not saved. Read it again, then choose.
            </p>
          ) : (
            <FormError error={save.error} />
          )}
        </div>
      )}
    </Card>
  );
}
