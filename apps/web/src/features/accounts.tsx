"use client";

import type { Schemas } from "@aadhi/contracts";
import { CURRENCY_EXPONENTS } from "@aadhi/sdk";
import { Plus, Upload } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { SelectField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { ACCOUNT_KIND, MODE, copy } from "@/lib/copy";
import { formatDateTime, isPositiveDecimal } from "@/lib/format";
import { useCreateAccount } from "@/lib/queries";

type Account = Schemas["Account"];

const STATUS: Record<Account["status"], string> = { ACTIVE: "Active", SUSPENDED: "Suspended", CLOSED: "Closed" };

export function AccountsScreen() {
  const { accounts, account: current, select, isLoading, error, retry } = useAccount();
  const [creating, setCreating] = useState(false);

  const columns: ReadonlyArray<Column<Account>> = [
    {
      key: "name",
      header: "Account",
      primary: true,
      cell: (account) => (
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{account.name}</span>
          {account.simulated ? <SimulatedBadge /> : null}
          {account.account_id === current?.account_id ? <Badge tone="accent">Showing</Badge> : null}
        </span>
      ),
    },
    {
      key: "kind",
      header: "Type",
      cell: (account) => (account.broker ? `${ACCOUNT_KIND[account.kind]} (${account.broker})` : ACCOUNT_KIND[account.kind]),
    },
    { key: "mode", header: "Mode", cell: (account) => MODE[account.mode] },
    { key: "currency", header: "Currency", cell: (account) => account.base_currency },
    {
      key: "status",
      header: "Status",
      cell: (account) => <Badge tone={account.status === "ACTIVE" ? "positive" : "neutral"}>{STATUS[account.status]}</Badge>,
    },
    { key: "created", header: "Created", cell: (account) => <span className="num">{formatDateTime(account.created_at)}</span> },
    {
      key: "use",
      header: "",
      cell: (account) =>
        account.status !== "CLOSED" && account.account_id !== current?.account_id ? (
          <Button size="sm" onClick={() => select(account.account_id)} aria-label={`Show ${account.name}`}>
            Show
          </Button>
        ) : null,
    },
  ];

  return (
    <>
      <PageHeader
        title={copy.accounts}
        actions={
          <>
            <Link href="/import" className={buttonClass()}>
              <Upload aria-hidden="true" className="size-4" />
              {copy.importTrades}
            </Link>
            <Button variant="primary" onClick={() => setCreating(true)} icon={<Plus aria-hidden="true" className="size-4" />}>
              New paper account
            </Button>
          </>
        }
      >
        Paper accounts trade on the simulated venue. Imported accounts hold read-only history from your files.
      </PageHeader>
      <Card flush>
        {isLoading ? (
          <Loading label="Loading accounts" />
        ) : error ? (
          <Failure error={error} onRetry={retry} what="accounts" />
        ) : !accounts || accounts.length === 0 ? (
          <Empty title="You have no account yet">
            Create a paper account to start. It uses simulated money on a simulated venue.
          </Empty>
        ) : (
          <DataList caption="Accounts" columns={columns} rows={accounts} rowKey={(account) => account.account_id} />
        )}
      </Card>
      <Dialog open={creating} onClose={() => setCreating(false)} title="New paper account">
        <CreateAccountForm
          onDone={(created) => {
            if (created) select(created.account_id);
            setCreating(false);
          }}
        />
      </Dialog>
    </>
  );
}

const CURRENCIES = Object.keys(CURRENCY_EXPONENTS).sort();

function CreateAccountForm({ onDone }: { onDone: (created: Account | null) => void }) {
  const [name, setName] = useState("");
  const [currency, setCurrency] = useState(CURRENCIES.includes("INR") ? "INR" : (CURRENCIES[0] ?? ""));
  const [cash, setCash] = useState("1000000");
  const create = useCreateAccount();
  const { keyFor, reset } = useIdempotencyKey();

  const cashText = cash.trim().replaceAll(",", "");
  const cashError = cashText !== "" && !isPositiveDecimal(cashText) ? "Enter an amount above zero, such as 1000000." : undefined;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (cashError || cashText === "") return;
    const body: Schemas["AccountCreate"] = {
      name: name.trim(),
      kind: "PAPER",
      base_currency: currency,
      // Sent as the exact text typed, never as a JavaScript number.
      starting_cash: { amount: cashText, currency },
    };
    create.mutate(
      { body, key: keyFor(body) },
      {
        onSuccess(created) {
          reset();
          onDone(created);
        },
      },
    );
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      <TextField
        label="Name"
        required
        maxLength={80}
        autoComplete="off"
        value={name}
        onChange={(event) => setName(event.target.value)}
      />
      <SelectField label="Currency" value={currency} onChange={(event) => setCurrency(event.target.value)}>
        {CURRENCIES.map((code) => (
          <option key={code} value={code}>
            {code}
          </option>
        ))}
      </SelectField>
      <TextField
        label="Starting cash"
        hint="Simulated money. It is not real and cannot be withdrawn."
        required
        inputMode="decimal"
        autoComplete="off"
        value={cash}
        error={cashError}
        onChange={(event) => setCash(event.target.value)}
      />
      <FormError error={create.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={() => onDone(null)}>Cancel</Button>
        <Button type="submit" variant="primary" busy={create.isPending} disabled={name.trim() === "" || Boolean(cashError)}>
          Create account
        </Button>
      </div>
    </form>
  );
}
