"use client";

import type { Schemas } from "@aadhi/contracts";
import { ShieldCheck, ShieldQuestion, TriangleAlert } from "lucide-react";
import { useRef, useState } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { TextField } from "@/components/ui/field";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { FormError, Loading } from "@/components/ui/states";
import { ApiProvider } from "@/lib/api";
import { brand } from "@/lib/brand";
import { RECORD_EVENT, VERIFICATION } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import { useCheckRecord } from "@/lib/queries";
import { MAX_RECORD_BYTES, noticeOf, readRecord, type SignedRecord } from "@/lib/record";
import { EventFacts } from "./event-facts";

type Verdict = Schemas["PassportVerification"];

export function CheckRecordScreen() {
  return (
    <ApiProvider>
      <CheckRecordForm />
    </ApiProvider>
  );
}

/** For anybody who was given a decision record: is it genuine, and what does it say? */
export function CheckRecordForm() {
  const check = useCheckRecord();
  const [refused, setRefused] = useState<string>();
  const [record, setRecord] = useState<SignedRecord | null>(null);
  // Only the file chosen last may set what is on the screen.
  const latest = useRef(0);

  async function choose(file: File | undefined) {
    const turn = ++latest.current;
    check.reset();
    setRecord(null);
    setRefused(undefined);
    if (!file) return;
    if (file.size > MAX_RECORD_BYTES) {
      setRefused("This file is too large to be a decision record that can be checked here.");
      return;
    }
    const text = await file.text().catch(() => null);
    if (turn !== latest.current) return;
    const found = text === null ? null : readRecord(text);
    if (text === null || found === null) {
      setRefused(`This is not a signed record of ${brand.shortName}. Choose the file named “Signed record (JSON)”. A PDF, a CSV file or a picture cannot be checked.`);
      return;
    }
    setRecord(found);
    check.mutate(text);
  }

  return (
    <div className="space-y-4 text-sm">
      <p className="text-fg-muted">
        {brand.shortName} signs a record of every trade decision when it is made. If somebody gave you one, choose the file to see
        whether it is genuine. You need no account, and the file is not kept.
      </p>
      <TextField
        label="Signed record (JSON file)"
        type="file"
        accept=".json,application/json,text/plain"
        error={refused}
        className="py-2 file:mr-3 file:rounded-md file:border-0 file:bg-muted file:px-3 file:py-1 file:text-sm file:font-medium"
        onChange={(event) => void choose(event.target.files?.[0])}
      />
      {check.isPending ? <Loading label="Checking the record" /> : null}
      <FormError error={check.error} />
      {check.data && record ? <Result verdict={check.data} record={record} /> : null}
    </div>
  );
}

/** These say that the record cannot be confirmed, not that somebody changed it. */
const UNDECIDED: ReadonlySet<Verdict["status"]> = new Set(["REVOKED_KEY", "UNSUPPORTED_VERSION"]);

function Result({ verdict, record }: { verdict: Verdict; record: SignedRecord }) {
  if (!verdict.valid) {
    const undecided = UNDECIDED.has(verdict.status);
    const Icon = undecided ? ShieldQuestion : TriangleAlert;
    const step = verdict.first_failed_sequence;
    return (
      <div role="alert" className={undecided ? "rounded-lg bg-warning-soft px-3 py-2 text-warning" : "rounded-lg bg-negative-soft px-3 py-2 text-negative"}>
        <p className="flex items-center gap-2 font-semibold">
          <Icon aria-hidden="true" className="size-4 shrink-0" />
          {undecided ? "This record cannot be confirmed" : "This record is not genuine"}
        </p>
        <p className="mt-1">
          {VERIFICATION[verdict.status]}
          {typeof step === "number" ? ` The first problem is at step ${step + 1}.` : ""} Do not rely on what it says.
        </p>
      </div>
    );
  }
  return (
    <>
      <div role="status" className="rounded-lg bg-positive-soft px-3 py-2 text-positive">
        <p className="flex items-center gap-2 font-semibold">
          <ShieldCheck aria-hidden="true" className="size-4 shrink-0" />
          This record is genuine
        </p>
        <p className="mt-1">
          {brand.shortName} signed it, and nothing in it was changed, removed or moved since.
        </p>
      </div>
      <section aria-labelledby="record-says" className="space-y-3">
        <h2 id="record-says" className="flex flex-wrap items-center justify-between gap-2 font-semibold">
          What the record says
          <SimulatedBadge />
        </h2>
        <SharingNotice text={noticeOf(record)} />
        <dl className="space-y-1">
          <Item label="Reference">{record.decision_id}</Item>
          <Item label="Copy made">{formatDateTime(record.exported_at)}</Item>
        </dl>
        <ol className="space-y-3">
          {record.events.map((event) => (
            <li key={event.sequence} className="border-l-2 border-line pl-3">
              <p className="flex flex-wrap items-baseline justify-between gap-x-4">
                <span className="font-medium">{RECORD_EVENT[event.event_type]}</span>
                <span className="num text-xs text-fg-muted">{formatDateTime(event.event_time)}</span>
              </p>
              <EventFacts event={event} amounts={false} />
            </li>
          ))}
        </ol>
      </section>
      <section aria-labelledby="record-limits" className="space-y-2 rounded-lg border border-line p-3 text-fg-muted">
        <h2 id="record-limits" className="font-semibold text-fg">
          What this does not tell you
        </h2>
        <ul className="list-disc space-y-1 pl-5">
          <li>Whose account it is, or whether the person who gave it to you is that person.</li>
          <li>Whether there are other records. Somebody can show you a good trade and leave out the bad ones.</li>
          <li>What happened after the copy was made.</li>
          <li>That the decision was a good one. The trades are simulated, and no real money was used.</li>
        </ul>
      </section>
    </>
  );
}

function Item({ label, children }: { label: string; children: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="shrink-0 text-fg-muted">{label}</dt>
      <dd className="num min-w-0 text-right break-all">{children}</dd>
    </div>
  );
}
