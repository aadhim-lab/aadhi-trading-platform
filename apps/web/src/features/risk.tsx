"use client";

import type { Schemas } from "@aadhi/contracts";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { CheckboxField, TextAreaField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { HALT_SCOPE, copy } from "@/lib/copy";
import { formatDateTime, shorten } from "@/lib/format";
import { useHalts, useMe, useResumeHalt, useRiskEvents } from "@/lib/queries";
import { canSetLimits } from "@/lib/roles";
import { EmergencyStopButton } from "./emergency-stop";
import { RISK_COLUMNS } from "./home";
import { LossLimitsCard } from "./loss-limits";
import { MandatesCard } from "./mandates";
import { LimitsCard } from "./risk-limits";

type Halt = Schemas["Halt"];

export function RiskScreen() {
  const { account } = useAccount();
  const halts = useHalts();
  const roles = useMe().data?.membership.roles ?? [];
  const mayResume = (halt: Halt) => (halt.scope === "PLATFORM" ? roles.includes("PLATFORM_SUPPORT") : canSetLimits(roles));
  const [resuming, setResuming] = useState<Halt | null>(null);

  const columns: ReadonlyArray<Column<Halt>> = [
    {
      key: "scope",
      header: "What is stopped",
      primary: true,
      cell: (halt) => (
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{HALT_SCOPE[halt.scope]}</span>
          {halt.scope_id ? (
            <span className="num text-xs text-fg-muted" title={halt.scope_id}>
              {shorten(halt.scope_id)}
            </span>
          ) : null}
          <Badge tone={halt.status === "ACTIVE" ? "negative" : "neutral"}>
            {halt.status === "ACTIVE" ? "Stopped" : "Resumed"}
          </Badge>
          {halt.status === "ACTIVE" && halt.unresolved_exposure ? <Badge tone="warning">Orders still open</Badge> : null}
        </span>
      ),
    },
    { key: "reason", header: "Reason", cell: (halt) => halt.reason },
    { key: "orders", header: "Open orders then", numeric: true, cell: (halt) => halt.open_orders_at_halt },
    { key: "cancels", header: "Cancels sent", numeric: true, cell: (halt) => halt.cancel_requests_sent },
    { key: "when", header: "Stopped", cell: (halt) => <span className="num">{formatDateTime(halt.created_at)}</span> },
    {
      key: "resumed",
      header: "Resumed",
      cell: (halt) =>
        halt.resumed_at ? (
          <span className="num">{formatDateTime(halt.resumed_at)}</span>
        ) : mayResume(halt) ? (
          <Button size="sm" onClick={() => setResuming(halt)}>
            Resume
          </Button>
        ) : (
          <span className="text-fg-muted">
            {halt.scope === "PLATFORM" ? "Platform support must resume" : "An administrator or risk officer must resume"}
          </span>
        ),
    },
  ];

  return (
    <>
      <PageHeader title={copy.risk} actions={<EmergencyStopButton />}>
        <span>Every order is checked by an independent risk service. If it cannot answer, the answer is no.</span>
        <Link href="/risk/eligibility" className="font-medium text-accent-text underline underline-offset-4">
          {copy.eligibility}
        </Link>
      </PageHeader>
      <div className="space-y-4">
        <Card title="Emergency stops" flush>
          {halts.isPending ? (
            <Loading label="Loading emergency stops" />
          ) : halts.isError ? (
            <Failure error={halts.error} onRetry={() => void halts.refetch()} what="emergency stops" />
          ) : halts.data.length === 0 ? (
            <Empty title="Trading has never been stopped">
              Use Emergency stop to refuse new orders at once. Stops and resumes are listed here.
            </Empty>
          ) : (
            <DataList caption="Emergency stops" columns={columns} rows={halts.data} rowKey={(halt) => halt.halt_id} />
          )}
        </Card>
        {account?.kind === "PAPER" ? (
          <>
            <LossLimitsCard accountId={account.account_id} />
            <LimitsCard key={account.account_id} account={account} />
            <MandatesCard accountId={account.account_id} name={account.name} />
            <DecisionsCard accountId={account.account_id} name={account.name} />
          </>
        ) : null}
      </div>
      <Dialog open={resuming !== null} onClose={() => setResuming(null)} title="Resume trading">
        {resuming ? <ResumeForm halt={resuming} onDone={() => setResuming(null)} /> : null}
      </Dialog>
    </>
  );
}

function DecisionsCard({ accountId, name }: { accountId: string; name: string }) {
  const events = useRiskEvents(accountId);
  return (
    <Card title={`Risk decisions for ${name}`} flush>
      {events.isPending ? (
        <Loading label="Loading risk decisions" />
      ) : events.isError ? (
        <Failure error={events.error} onRetry={() => void events.refetch()} what="risk decisions" />
      ) : events.data.length === 0 ? (
        <Empty title="No risk decisions yet" />
      ) : (
        <DataList
          caption="Risk decisions"
          columns={RISK_COLUMNS}
          rows={events.data}
          rowKey={(decision) => decision.risk_decision_id}
        />
      )}
    </Card>
  );
}

function ResumeForm({ halt, onDone }: { halt: Halt; onDone: () => void }) {
  const [note, setNote] = useState("");
  const [reconciled, setReconciled] = useState(false);
  const resume = useResumeHalt();
  const { keyFor, reset } = useIdempotencyKey();

  function submit(event: FormEvent) {
    event.preventDefault();
    const body: Schemas["HaltResume"] = { approval_note: note.trim(), reconciliation_confirmed: reconciled };
    resume.mutate(
      { haltId: halt.halt_id, body, key: keyFor(body) },
      {
        onSuccess() {
          reset();
          onDone();
        },
      },
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <p className="text-sm text-fg-muted">
        Resuming lets new orders through again for: {HALT_SCOPE[halt.scope].toLowerCase()}. It is never automatic and
        your approval is recorded.
      </p>
      {halt.unresolved_exposure ? (
        <p className="rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
          Some orders from before the stop are still open or unknown. Reconcile them before you resume.
        </p>
      ) : null}
      <TextAreaField
        label="Approval note"
        hint="Why it is safe to resume. Recorded in the audit trail."
        required
        maxLength={500}
        value={note}
        onChange={(event) => setNote(event.target.value)}
      />
      <CheckboxField
        label="I have checked that orders and positions are reconciled"
        checked={reconciled}
        onChange={(event) => setReconciled(event.target.checked)}
      />
      <FormError error={resume.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Keep stopped</Button>
        <Button type="submit" variant="primary" busy={resume.isPending} disabled={note.trim() === "" || !reconciled}>
          Resume trading
        </Button>
      </div>
    </form>
  );
}
