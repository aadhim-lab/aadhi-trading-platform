"use client";

import type { Schemas } from "@aadhi/contracts";
import { CircleCheck, FileUp } from "lucide-react";
import type { Route } from "next";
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
import { formatDateTime, formatIndianDateTime, formatMoney, formatQuantity, shorten } from "@/lib/format";
import { useConfirmImport, useCreateAccount, useCreateImport, useReadImportColumns } from "@/lib/queries";
import { ColumnsForm, IsinForm } from "./import-columns";

type ImportJob = Schemas["ImportJob"];
type ImportIssue = Schemas["ImportIssue"];

/** The same limit the import service applies, checked here first to save a wasted upload. */
export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;
const NEW_ACCOUNT = "new";

type Kind = "ZERODHA" | "OTHER";

function sourceOf(file: File, kind: Kind): Schemas["ImportSource"] | null {
  const name = file.name.toLowerCase();
  if (name.endsWith(".csv")) return kind === "ZERODHA" ? "ZERODHA_TRADEBOOK_CSV" : "GENERIC_CSV";
  if (name.endsWith(".xlsx")) return kind === "ZERODHA" ? "ZERODHA_TRADEBOOK_XLSX" : "GENERIC_CSV";
  return null;
}

/** The short form an account keeps of a broker's name, or null when the name gives none. */
function brokerCode(name: string): string | null {
  const code = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^[0-9_]+/, "").slice(0, 32).replace(/_+$/, "");
  return code.length > 1 ? code : null;
}

/** What was chosen in the first step, kept while the columns are being chosen. */
interface Draft {
  kind: Kind;
  /** Null until the person chooses, so that the account shown on arrival can still load. */
  accountId: string | null;
  name: string;
  file: File | null;
}

type Step =
  | { at: "file" }
  | { at: "columns"; read: Schemas["ImportFileColumns"]; mapping?: Schemas["ImportMapping"] }
  | { at: "check"; job: ImportJob; read?: Schemas["ImportFileColumns"] };

const DEFAULT_NAME: Record<Kind, string> = { ZERODHA: "Zerodha history", OTHER: "Trade history" };

export function ImportScreen() {
  const [draft, setDraft] = useState<Draft>({ kind: "ZERODHA", accountId: null, name: DEFAULT_NAME.ZERODHA, file: null });
  const [step, setStep] = useState<Step>({ at: "file" });
  const again = () => {
    setDraft({ ...draft, file: null });
    setStep({ at: "file" });
  };
  const { accounts, account: current, select, isLoading, error, retry } = useAccount();
  const createAccount = useCreateAccount();
  const upload = useCreateImport();
  const accountKey = useIdempotencyKey();
  const uploadKey = useIdempotencyKey();
  const imported = (accounts ?? []).filter((account) => account.kind === "IMPORTED" && account.status === "ACTIVE");
  const accountId =
    draft.accountId ??
    (current?.kind === "IMPORTED" && current.status === "ACTIVE" ? current.account_id : (imported[0]?.account_id ?? NEW_ACCOUNT));

  /** Opens the account if a new one was asked for, then sends the file to be read. */
  async function send(mapping?: Schemas["ImportMapping"]) {
    const { file, kind } = draft;
    const source = file ? sourceOf(file, kind) : null;
    if (!file || !source) return;
    try {
      let target = accountId;
      if (target === NEW_ACCOUNT) {
        const body: Schemas["AccountCreate"] = {
          name: draft.name.trim(),
          kind: "IMPORTED",
          base_currency: "INR",
          broker: mapping ? brokerCode(mapping.broker) : "zerodha",
        };
        const created = await createAccount.mutateAsync({ body, key: accountKey.keyFor(body) });
        target = created.account_id;
        setDraft({ ...draft, accountId: target });
      }
      // The same file for the same account keeps its key, so a second press cannot import twice.
      const intent = { target, source, name: file.name, size: file.size, modified: file.lastModified };
      const key = uploadKey.keyFor(mapping ? { ...intent, mapping } : intent);
      const job = await upload.mutateAsync({ accountId: target, source, file, mapping, key });
      select(target);
      setStep({ at: "check", job, ...(step.at === "file" ? {} : { read: step.read }) });
    } catch {
      // Shown by the step from the mutation's own error.
    }
  }

  const sending = { busy: createAccount.isPending || upload.isPending, error: createAccount.error ?? upload.error };
  /** How the file on the last step was read, to go back to it or to read it again. */
  const columnsOf = step.at === "check" && step.read && step.job.mapping ? { read: step.read, mapping: step.job.mapping } : null;
  return (
    <>
      <PageHeader title={copy.importTrades}>
        Add your own trade history from a file of your broker. It is read-only history: nothing here places an order.
      </PageHeader>
      {step.at === "check" ? (
        <Preview
          job={step.job}
          onJob={(job) => setStep({ ...step, job })}
          onAgain={again}
          onColumns={columnsOf ? () => setStep({ at: "columns", ...columnsOf }) : undefined}
          onIsins={
            columnsOf
              ? (isins) => void send({ ...columnsOf.mapping, isins: { ...columnsOf.mapping.isins, ...isins } })
              : undefined
          }
          sending={sending}
        />
      ) : step.at === "columns" ? (
        <ColumnsForm read={step.read} initial={step.mapping} onBack={again} onSubmit={(mapping) => void send(mapping)} {...sending} />
      ) : isLoading ? (
        <Loading rows={4} label="Loading accounts" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : (
        <UploadForm
          draft={{ ...draft, accountId }}
          accounts={imported}
          onChange={setDraft}
          onSend={() => void send()}
          onRead={(read) => setStep({ at: "columns", read })}
          {...sending}
        />
      )}
    </>
  );
}

function UploadForm({
  draft,
  accounts,
  onChange,
  onSend,
  onRead,
  busy,
  error,
}: {
  draft: Draft & { accountId: string };
  accounts: Schemas["Account"][];
  onChange: (draft: Draft) => void;
  onSend: () => void;
  onRead: (read: Schemas["ImportFileColumns"]) => void;
  busy: boolean;
  error: Error | null;
}) {
  const columns = useReadImportColumns();
  const { kind, accountId, name, file } = draft;
  const source = file ? sourceOf(file, kind) : null;
  const fileError = !file
    ? undefined
    : source === null
      ? `Choose a .csv or .xlsx ${kind === "ZERODHA" ? "tradebook" : "trade"} file.`
      : file.size === 0
        ? "This file is empty."
        : file.size > MAX_IMPORT_BYTES
          ? "This file is larger than 10 MB."
          : undefined;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!file || !source || fileError) return;
    if (kind === "ZERODHA") onSend();
    else columns.mutate({ source, file }, { onSuccess: onRead });
  }

  return (
    <Card title="Choose a file" className="max-w-2xl">
      <form onSubmit={submit} className="space-y-4">
        <SelectField
          label="Broker"
          value={kind}
          onChange={(event) => {
            const next = event.target.value as Kind;
            columns.reset();
            onChange({ ...draft, kind: next, name: name === DEFAULT_NAME[kind] ? DEFAULT_NAME[next] : name });
          }}
        >
          <option value="ZERODHA">Zerodha</option>
          <option value="OTHER">Another broker</option>
        </SelectField>
        <SelectField
          label="Account"
          hint="Imported trades go to an imported account, apart from paper trading."
          value={accountId}
          onChange={(event) => onChange({ ...draft, accountId: event.target.value })}
        >
          {accounts.map((account) => (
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
            onChange={(event) => onChange({ ...draft, name: event.target.value })}
          />
        ) : null}
        <TextField
          key={kind}
          label={kind === "ZERODHA" ? "Tradebook file" : "Trade file"}
          type="file"
          accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          hint={
            kind === "ZERODHA"
              ? "In Zerodha Console, open Reports, then Tradebook, and download the file. CSV or XLSX, up to 10 MB."
              : "A file with one row for each trade, often called trade history or trade book. CSV or XLSX, up to 10 MB, prices in rupees. You say which column is which in the next step."
          }
          error={fileError}
          className="py-2 file:mr-3 file:rounded-md file:border-0 file:bg-muted file:px-3 file:py-1 file:text-sm file:font-medium"
          onChange={(event) => {
            columns.reset();
            onChange({ ...draft, file: event.target.files?.[0] ?? null });
          }}
        />
        <p className="text-xs text-fg-muted">
          You will see what the file contains before anything is added. The file is not checked with your broker, so it is
          shown as coming from your files.
        </p>
        <FormError error={error ?? columns.error} />
        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            busy={busy || columns.isPending}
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

const SAMPLE_COLUMNS: ReadonlyArray<Column<Schemas["ImportSampleRow"]>> = [
  { key: "row", header: "Row", numeric: true, cell: (row) => row.row },
  { key: "symbol", header: "Instrument", primary: true, cell: (row) => `${row.exchange}:${row.symbol}` },
  { key: "side", header: "Side", cell: (row) => (row.side === "BUY" ? "Buy" : "Sell") },
  { key: "quantity", header: "Quantity", numeric: true, cell: (row) => formatQuantity(row.quantity) },
  { key: "price", header: "Price", numeric: true, cell: (row) => formatMoney(row.price) },
  { key: "at", header: "Traded", cell: (row) => formatIndianDateTime(row.executed_at) },
];

const STATUS_TONE: Record<ImportJob["status"], Tone> = {
  RECEIVED: "neutral",
  PARSED: "accent",
  NEEDS_MAPPING: "warning",
  CONFIRMED: "accent",
  APPLIED: "positive",
  REJECTED: "negative",
};

function Preview({
  job,
  onJob,
  onAgain,
  onColumns,
  onIsins,
  sending,
}: {
  job: ImportJob;
  onJob: (job: ImportJob) => void;
  onAgain: () => void;
  /** Back to the choice of columns, for a file that was read with one. */
  onColumns: (() => void) | undefined;
  onIsins: ((isins: Record<string, string>) => void) | undefined;
  sending: { busy: boolean; error: Error | null };
}) {
  const confirm = useConfirmImport();
  const { keyFor } = useIdempotencyKey();
  const { counts } = job;
  const toAdd = counts.rows_new + counts.rows_amended;
  const applied = job.status === "APPLIED";
  const rejected = job.status === "REJECTED";
  // A trade without a time of day is added all the same, so it is not among the rows left out.
  const undated = (job.issues ?? []).filter((issue) => issue.kind === "AMBIGUOUS_TIMESTAMP").length;
  const issues = (job.issues ?? []).filter((issue) => issue.kind !== "AMBIGUOUS_TIMESTAMP");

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
        {counts.rows_kept ? (
          <p role="note" className="mt-4 rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning">
            {counts.rows_kept === 1 ? "1 row was" : `${counts.rows_kept} rows were`} added before and cannot be read this way.{" "}
            {counts.rows_kept === 1 ? "Its trade stays" : "Their trades stay"} in the account as added.
          </p>
        ) : null}
        {undated > 0 && !applied ? (
          <p role="note" className="mt-4 text-sm text-fg-muted">
            {undated === 1 ? "1 row has" : `${undated} rows have`} no time of day and {undated === 1 ? "is" : "are"} dated at the start of the day.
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
              <Link href={"/portfolio/checkup" as Route} className={buttonClass("secondary")}>
                {copy.checkup}
              </Link>
              <Link href="/portfolio" className={buttonClass("primary")}>
                See the {copy.portfolio.toLowerCase()}
              </Link>
            </>
          ) : (
            <>
              <Button onClick={onAgain}>{rejected ? "Choose another file" : "Cancel"}</Button>
              {onColumns ? <Button onClick={onColumns}>Change the columns</Button> : null}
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
      {onIsins && !applied && !rejected && (job.unmapped_symbols ?? []).length > 0 ? (
        <IsinForm symbols={job.unmapped_symbols!} onSubmit={onIsins} {...sending} />
      ) : null}
      {(job.sample ?? []).length > 0 && !applied ? (
        <Card title="The first rows as they were read" flush>
          <p className="px-4 pb-3 text-sm text-fg-muted">Compare them with your file, above all the dates.</p>
          <DataList caption="First rows" columns={SAMPLE_COLUMNS} rows={job.sample!} rowKey={(row) => String(row.row)} />
        </Card>
      ) : null}
      {issues.length > 0 && !rejected ? (
        <Card title={`Rows to check (${issues.length}${issues.length >= 500 ? " or more" : ""})`} flush>
          <DataList caption="Rows to check" columns={columns} rows={issues} rowKey={(issue) => `${issue.row}:${issue.kind}:${issue.message}`} />
        </Card>
      ) : null}
    </div>
  );
}
