"use client";

import type { Schemas } from "@aadhi/contracts";
import { ShieldCheck, ShieldX } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { copy } from "@/lib/copy";
import { formatDateTime, shorten } from "@/lib/format";
import { useAuditEvents, useAuditIntegrity } from "@/lib/queries";

type AuditEvent = Schemas["AuditEvent"];

const ACTOR: Record<AuditEvent["actor_type"], string> = { USER: "Person", SERVICE: "Service", SYSTEM: "System" };

const COLUMNS: ReadonlyArray<Column<AuditEvent>> = [
  { key: "action", header: "Action", primary: true, cell: (event) => <span className="font-medium">{event.action}</span> },
  { key: "when", header: "When", cell: (event) => <span className="num">{formatDateTime(event.occurred_at)}</span> },
  {
    key: "actor",
    header: "By",
    cell: (event) => (
      <span title={event.actor_id}>
        {ACTOR[event.actor_type]} <span className="num text-xs text-fg-muted">{shorten(event.actor_id)}</span>
      </span>
    ),
  },
  {
    key: "resource",
    header: "On",
    cell: (event) => (
      <span title={event.resource_id ?? undefined}>
        {event.resource_type}
        {event.resource_id ? <span className="num text-xs text-fg-muted"> {shorten(event.resource_id)}</span> : null}
      </span>
    ),
  },
  {
    key: "hash",
    header: "Record hash",
    cell: (event) => (
      <span className="num text-xs" title={event.record_hash}>
        {shorten(event.record_hash, 8, 8)}
      </span>
    ),
  },
];

export function AuditScreen() {
  const [draft, setDraft] = useState("");
  const [action, setAction] = useState("");
  const events = useAuditEvents(action);
  const integrity = useAuditIntegrity();
  const rows = events.data?.pages.flatMap((page) => page.items) ?? [];

  function filter(event: FormEvent) {
    event.preventDefault();
    setAction(draft.trim());
  }

  return (
    <>
      <PageHeader
        title={copy.audit}
        actions={
          <Button busy={integrity.isPending} onClick={() => integrity.mutate()}>
            Check integrity
          </Button>
        }
      >
        Every change is recorded here and cannot be edited. Each record carries the hash of the one before it.
      </PageHeader>

      {integrity.data ? (
        <div
          role="status"
          className={
            integrity.data.intact
              ? "mb-4 flex items-start gap-2 rounded-lg bg-positive-soft px-3 py-2 text-sm text-positive"
              : "mb-4 flex items-start gap-2 rounded-lg bg-negative-soft px-3 py-2 text-sm text-negative"
          }
        >
          {integrity.data.intact ? (
            <ShieldCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          ) : (
            <ShieldX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          )}
          <p>
            {integrity.data.intact
              ? `Intact. ${integrity.data.records_checked} records were checked and the chain is unbroken.`
              : `Broken. The chain fails at record ${integrity.data.first_broken_audit_id ?? "unknown"} after ${integrity.data.records_checked} records. Tell your compliance officer.`}
          </p>
        </div>
      ) : null}
      {integrity.error ? (
        <div className="mb-4">
          <FormError error={integrity.error} />
        </div>
      ) : null}

      <form onSubmit={filter} className="mb-4 flex flex-wrap items-end gap-2">
        <div className="w-full sm:w-72">
          <TextField
            label="Filter by action"
            placeholder="risk.halt.created"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
        </div>
        <Button type="submit">Apply</Button>
        {action ? (
          <Button
            variant="ghost"
            onClick={() => {
              setDraft("");
              setAction("");
            }}
          >
            Clear
          </Button>
        ) : null}
      </form>

      <Card flush>
        {events.isPending ? (
          <Loading rows={6} label="Loading the audit trail" />
        ) : events.isError ? (
          <Failure error={events.error} onRetry={() => void events.refetch()} what="the audit trail" />
        ) : rows.length === 0 ? (
          <Empty title={action ? "No records match this filter" : "No records yet"} />
        ) : (
          <DataList caption="Audit records" columns={COLUMNS} rows={rows} rowKey={(event) => event.audit_id} />
        )}
      </Card>
      {events.hasNextPage ? (
        <div className="mt-4 flex justify-center">
          <Button busy={events.isFetchingNextPage} onClick={() => void events.fetchNextPage()}>
            Load older records
          </Button>
        </div>
      ) : null}
    </>
  );
}
