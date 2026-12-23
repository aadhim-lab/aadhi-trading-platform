"use client";

import type { Schemas } from "@aadhi/contracts";
import { CircleCheck, FileUp } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card, Stat } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { IMPORT_ISSUE, IMPORT_STATUS, copy } from "@/lib/copy";
import { formatDateTime, shorten } from "@/lib/format";
import { useConfirmImport, useCreateAccount, useCreateImport } from "@/lib/queries";

type ImportJob = Schemas["ImportJob"];
type ImportIssue = Schemas["ImportIssue"];

/** The same limit the import service applies, checked here first to save a wasted upload. */
export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;
const NEW_ACCOUNT = "new";

function sourceOf(file: File): Schemas["ImportSource"] | null {
  const name = file.name.toLowerCase();
  if (name.endsWith(".csv")) return "ZERODHA_TRADEBOOK_CSV";
  if (name.endsWith(".xlsx")) return "ZERODHA_TRADEBOOK_XLSX";
  return null;
}

export function ImportScreen() {
  const [job, setJob] = useState<ImportJob | null>(null);
  return (
    <>
      <PageHeader title={copy.importTrades}>
        Add your own trade history from a Zerodha tradebook file. It is read-only history: nothing here places an order.
      </PageHeader>
      {job ? <Preview job={job} onJob={setJob} onAgain={() => setJob(null)} /> : <UploadForm onJob={setJob} />}
    </>
  );
}

function UploadForm({ onJob }: { onJob: (job: ImportJob) => void }) {
  const { accounts, account: current, select, isLoading, error, retry } = useAccount();
  const imported = (accounts ?? []).filter((account) => account.kind === "IMPORTED" && account.status === "ACTIVE");
  const [chosen, setChosen] = useState<string | null>(null);
  const [name, setName] = useState("Zerodha history");
  const [file, setFile] = useState<File | null>(null);
  const createAccount = useCreateAccount();
  const upload = useCreateImport();
  const accountKey = useIdempotencyKey();
  const uploadKey = useIdempotencyKey();

  if (isLoading) return <Loading rows={4} label="Loading accounts" />;
  if (error) return <Failure error={error} onRetry={retry} what="accounts" />;

  const accountId =
    chosen ?? (current?.kind === "IMPORTED" && current.status === "ACTIVE" ? current.account_id : (imported[0]?.account_id ?? NEW_ACCOUNT));
  const source = file ? sourceOf(file) : null;
  const fileError = !file
    ? undefined
    : source === null
      ? "Choose a .csv or .xlsx tradebook file."
      : file.size === 0
        ? "This file is empty."
        : file.size > MAX_IMPORT_BYTES
          ? "This file is larger than 10 MB."
          : undefined;
  const busy = createAccount.isPending || upload.isPending;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file || !source || fileError) return;
    try {
      let target = accountId;
      if (target === NEW_ACCOUNT) {
        const body: Schemas["AccountCreate"] = { name: name.trim(), kind: "IMPORTED", base_currency: "INR", broker: "zerodha" };
        const created = await createAccount.mutateAsync({ body, key: accountKey.keyFor(body) });
        target = created.account_id;
        setChosen(target);
      }
      // The same file for the same account keeps its key, so a second press cannot import twice.
      const key = uploadKey.keyFor({ target, source, name: file.name, size: file.size, modified: file.lastModified });
      const created = await upload.mutateAsync({ accountId: target, source, file, key });
      select(target);
      onJob(created);
    } catch {
      // Shown below from the mutation's own error.
    }
  }

  return (
    <Card title="Choose a file" className="max-w-2xl">
      <form onSubmit={(event) => void submit(event)} className="space-y-4">
        <SelectField
          label="Account"
          hint="Imported trades go to an imported account, apart from paper trading."
          value={accountId}
          onChange={(event) => setChosen(event.target.value)}
        >
          {imported.map((account) => (
            <option key={account.account_id} value={account.account_id}>
              {account.name}
            </option>
          ))}
          <option value={NEW_ACCOUNT}>New imported account</option>
        </SelectField>
        {accountId === NEW_ACCOUNT ? (
          <TextField
            label="Name of the new account"
            required
            maxLength={80}
            autoComplete="off"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        ) : null}
        <TextField
          label="Tradebook file"
          type="file"
          accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          hint="In Zerodha Console, open Reports, then Tradebook, and download the file. CSV or XLSX, up to 10 MB."
          error={fileError}
          className="py-2 file:mr-3 file:rounded-md file:border-0 file:bg-muted file:px-3 file:py-1 file:text-sm file:font-medium"
          onChange={(event) => setFile(event.target.files?.[0] ?? null)}
        />
        <p className="text-xs text-fg-muted">
          You will see what the file contains before anything is added. The file is not checked with your broker, so it is
          shown as coming from your files.
        </p>
        <FormError error={createAccount.error ?? upload.error} />
        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            busy={busy}
            disabled={!file || Boolean(fileError) || (accountId === NEW_ACCOUNT && name.trim() === "")}
            icon={<FileUp aria-hidden="true" className="size-4" />}
          >
            Read the file
          </Button>
        </div>
      </form>
    </Card>
  );
}

const STATUS_TONE: Record<ImportJob["status"], Tone> = {
  RECEIVED: "neutral",
  PARSED: "accent",
  NEEDS_MAPPING: "warning",
  CONFIRMED: "accent",
  APPLIED: "positive",
  REJECTED: "negative",
};

function Preview({ job, onJob, onAgain }: { job: ImportJob; onJob: (job: ImportJob) => void; onAgain: () => void }) {
  const confirm = useConfirmImport();
  const { keyFor } = useIdempotencyKey();
  const { counts } = job;
  const toAdd = counts.rows_new + counts.rows_amended;
  const applied = job.status === "APPLIED";
  const rejected = job.status === "REJECTED";
  const issues = job.issues ?? [];

  const columns: ReadonlyArray<Column<ImportIssue>> = [
    { key: "row", header: "Row", primary: true, numeric: true, cell: (issue) => (issue.row > 0 ? issue.row : "File") },
    { key: "kind", header: "Problem", cell: (issue) => IMPORT_ISSUE[issue.kind] },
    { key: "message", header: "Detail", cell: (issue) => issue.message },
  ];

  return (
    <div className="space-y-4">
      <Card
        title={applied ? "Import finished" : rejected ? "The file was rejected" : "Check before adding"}
        aside={<Badge tone={STATUS_TONE[job.status]}>{IMPORT_STATUS[job.status]}</Badge>}
      >
        {applied ? (
          <p role="status" className="mb-4 flex items-center gap-2 text-sm font-medium text-positive">
            <CircleCheck aria-hidden="true" className="size-4" />
            {toAdd === 1 ? "1 trade was added to the account." : `${toAdd} trades were added to the account.`}
          </p>
        ) : null}
        {rejected ? (
          <p role="alert" className="text-sm text-negative">
            {issues[0]?.message ?? "The file could not be read."} Nothing was added.
          </p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-4 gap-y-5 md:grid-cols-3">
            <Stat label="Rows in the file">{counts.rows_total}</Stat>
            <Stat label={applied ? "New trades added" : "New trades"}>{counts.rows_new}</Stat>
            <Stat label="Corrections" hint="Trades that replace an earlier version of themselves.">
              {counts.rows_amended}
            </Stat>
            <Stat label="Already imported" hint="Left out, so nothing is counted twice.">
              {counts.rows_duplicate}
            </Stat>
            <Stat label="Not recognised" hint="The instrument is not in the list yet. Left out.">
              {counts.rows_unmapped}
            </Stat>
            <Stat label="Not valid" hint="Left out.">
              {counts.rows_invalid}
            </Stat>
          </dl>
        )}
        {job.duplicate_of && !applied ? (
          <p role="note" className="mt-4 rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
            This exact file was sent for this account before. Trades already imported are not added again.
          </p>
        ) : null}
        <p className="mt-4 text-xs text-fg-muted">
          <span className="num" title={job.source_sha256}>
            File fingerprint {shorten(job.source_sha256)}
          </span>
          {" · "}
          <span className="num">Read {formatDateTime(job.created_at)}</span>
        </p>
        <FormError error={confirm.error} />
        <div className="mt-4 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          {applied ? (
            <>
              <Button onClick={onAgain}>Import another file</Button>
              <Link href="/portfolio" className={buttonClass("primary")}>
                See the {copy.portfolio.toLowerCase()}
              </Link>
            </>
          ) : (
            <>
              <Button onClick={onAgain}>{rejected ? "Choose another file" : "Cancel"}</Button>
              {rejected ? null : (
                <Button
                  variant="primary"
                  busy={confirm.isPending}
                  disabled={toAdd === 0}
                  onClick={() =>
                    confirm.mutate({ importId: job.import_id, key: keyFor({ confirm: job.import_id }) }, { onSuccess: onJob })
                  }
                >
                  {toAdd === 0 ? "Nothing new to add" : toAdd === 1 ? "Add 1 trade" : `Add ${toAdd} trades`}
                </Button>
              )}
            </>
          )}
        </div>
      </Card>
      {issues.length > 0 && !rejected ? (
        <Card title={`Rows left out (${issues.length}${issues.length >= 500 ? " or more" : ""})`} flush>
          <DataList caption="Rows left out" columns={columns} rows={issues} rowKey={(issue) => `${issue.row}:${issue.kind}:${issue.message}`} />
        </Card>
      ) : null}
    </div>
  );
}
