"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { DECISION, SIDE, SIGNAL_STATUS, copy } from "@/lib/copy";
import { formatDateTime, formatQuantity, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useAccounts, useChangeSignalSource, useInstrument, useMe, useSignals, useSignalSources, useStrategies, type SignalSourceChange } from "@/lib/queries";
import { canTrade } from "@/lib/roles";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";
import { StepUpPrompt, needsStepUp } from "./step-up";
import { AddTradingViewForm, AlertMessage } from "./tradingview";
import { Notice } from "./trade";
import { versionInForce } from "./version-approval";

type Source = Schemas["SignalSource"];
type Receipt = Schemas["SignalReceipt"];
type Strategy = Schemas["Strategy"];

const PUBLIC_KEY = /^[A-Za-z0-9+/]{43}=$/;
const STRATEGY_REF = /^[A-Za-z0-9][A-Za-z0-9._:@/-]*$/;
const TONE: Record<Receipt["status"], Tone> = { ACCEPTED_AS_CANDIDATE: "positive", QUARANTINED: "warning", REJECTED: "negative", DUPLICATE: "neutral" };
const KEY_HINT = "44 characters that end with =. Only the public half: the private key stays with the program and is never typed here.";

/** Sends one change, and once more with the same key after a fresh authenticator code. */
function useChange(onDone: () => void) {
  const change = useChangeSignalSource();
  const { keyFor, reset } = useIdempotencyKey();
  const send = (asked: SignalSourceChange) =>
    change.mutate(
      { ...asked, key: keyFor(asked) },
      {
        onSuccess: () => {
          reset();
          onDone();
        },
      },
    );
  return { change, send };
}

/** Programs outside the platform that may send signals, what each may say, and what it said. */
export function SignalSourcesScreen() {
  const me = useMe();
  const sources = useSignalSources();
  const { account } = useAccount();
  const [adding, setAdding] = useState<"none" | "program" | "tradingview">("none");
  const mayAdd = me.data ? canTrade(me.data.membership.roles) : false;
  const add = mayAdd && account?.kind === "PAPER" && adding === "none" ? (
    <div className="flex flex-wrap justify-center gap-2 sm:justify-start">
      <Button variant="primary" onClick={() => setAdding("tradingview")}>
        Connect TradingView
      </Button>
      <Button onClick={() => setAdding("program")}>Add a program</Button>
    </div>
  ) : null;
  return (
    <>
      <Link href="/strategies" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.strategies}
      </Link>
      <PageHeader title={copy.signalSources}>
        <SimulatedBadge />
        <span>TradingView, or a program of yours or of a partner, can send signals here. Each is checked and assessed for you to read. It never becomes an order by itself.</span>
      </PageHeader>
      <div className="space-y-4">
        {adding !== "none" && account ? <AddSource key={`${adding} ${account.account_id}`} what={adding} account={account} onDone={() => setAdding("none")} /> : null}
        {mayAdd && account && account.kind !== "PAPER" ? <Notice>A source needs a paper account. Choose one at the top of the page.</Notice> : null}
        {sources.isPending ? (
          <Loading rows={4} label="Loading the sources" />
        ) : sources.isError ? (
          <Failure error={sources.error} onRetry={() => void sources.refetch()} what="the sources" />
        ) : sources.data.length === 0 ? (
          adding !== "none" ? null : (
            <Card>
              <Empty title="Nothing may send signals yet" action={add}>
                Connect TradingView or add a program to let one in. You name the account, the strategies, the instruments and the largest quantity it may ever send.
              </Empty>
            </Card>
          )
        ) : (
          <>
            {add}
            {sources.data.map((source) => (
              <SourceCard key={source.source_id} source={source} mayAdd={mayAdd} />
            ))}
          </>
        )}
      </div>
    </>
  );
}

function AddSource({ what, account, onDone }: { what: "program" | "tradingview"; account: Schemas["Account"]; onDone: () => void }) {
  const strategies = useStrategies();
  const rows = (strategies.data?.pages.flatMap((page) => page.items) ?? []).filter((item) => item.versions.length > 0 && item.status !== "SUSPENDED" && item.status !== "RETIRED");
  if (strategies.isPending) return <Loading rows={4} label="Loading your strategies" />;
  if (strategies.isError) return <Failure error={strategies.error} onRetry={() => void strategies.refetch()} what="your strategies" />;
  if (rows.length === 0) {
    return <Notice>Save a strategy first. A signal is assessed with the tests of the strategy it names, so there has to be one.</Notice>;
  }
  const Form = what === "tradingview" ? AddTradingViewForm : AddSourceForm;
  return <Form account={account} strategies={rows} onDone={onDone} />;
}

function AddSourceForm({ account, strategies, onDone }: { account: Schemas["Account"]; strategies: readonly Strategy[]; onDone: () => void }) {
  const [name, setName] = useState("");
  const [publicKey, setPublicKey] = useState("");
  const [strategyId, setStrategyId] = useState(strategies[0]!.strategy_id);
  const [ref, setRef] = useState("strategy-1");
  const [picked, setPicked] = useState<readonly string[]>([]);
  const [quantity, setQuantity] = useState("");
  const [checked, setChecked] = useState(false);
  const { change, send } = useChange(onDone);
  const strategy = strategies.find((item) => item.strategy_id === strategyId) ?? strategies[0]!;
  const version = versionInForce(strategy) ?? strategy.versions[strategy.versions.length - 1]!;
  const most = plainDecimal(quantity);
  const wrong = {
    name: name.trim() === "" ? "Give it a name." : undefined,
    key: PUBLIC_KEY.test(publicKey.trim()) ? undefined : "This is not an Ed25519 public key in base64.",
    ref: STRATEGY_REF.test(ref.trim()) ? undefined : "Letters, digits and . _ : @ / - without spaces.",
    picked: picked.length === 0 ? "Choose at least one instrument." : undefined,
    quantity: isPositiveDecimal(most) ? undefined : "Enter a quantity above zero.",
  };

  function submit(event?: FormEvent) {
    event?.preventDefault();
    setChecked(true);
    if (Object.values(wrong).some(Boolean)) return;
    send({
      change: "create",
      body: {
        name: name.trim(),
        account_id: account.account_id,
        public_key: publicKey.trim(),
        strategies: [{ strategy_ref: ref.trim(), strategy_version_id: version.strategy_version_id }],
        instrument_ids: [...picked],
        max_quantity: most,
        max_per_minute: 10,
      },
    });
  }

  return (
    <Card title="Add a program">
      <form onSubmit={submit} noValidate className="max-w-xl space-y-4">
        <p className="text-sm text-fg-muted">
          For the account {account.name}. What you set here cannot be widened later. For more, add another source.
        </p>
        <TextField label="Name" maxLength={80} autoComplete="off" value={name} onChange={(event) => setName(event.target.value)} error={checked ? wrong.name : undefined} />
        <TextField
          label="Public key of the program"
          hint={KEY_HINT}
          autoComplete="off"
          spellCheck={false}
          maxLength={60}
          value={publicKey}
          onChange={(event) => setPublicKey(event.target.value)}
          error={checked ? wrong.key : undefined}
        />
        <SelectField label="Strategy that its signals follow" hint="Its own tests give the forecast. What the sender expects is not asked." value={strategyId} onChange={(event) => setStrategyId(event.target.value)}>
          {strategies.map((item) => (
            <option key={item.strategy_id} value={item.strategy_id}>
              {item.name}
            </option>
          ))}
        </SelectField>
        <TextField label="What the program calls that strategy" autoComplete="off" maxLength={80} value={ref} onChange={(event) => setRef(event.target.value)} error={checked ? wrong.ref : undefined} />
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Instruments it may name</legend>
          {picked.length > 0 ? (
            <ul className="flex flex-wrap gap-2">
              {picked.map((id) => (
                <li key={id}>
                  <PickedInstrument id={id} onRemove={() => setPicked(picked.filter((item) => item !== id))} />
                </li>
              ))}
            </ul>
          ) : checked ? (
            <p className="text-sm text-negative-text">{wrong.picked}</p>
          ) : null}
          {picked.length < 50 ? <InstrumentPicker onPick={(id) => setPicked((now) => (now.includes(id) ? now : [...now, id]))} /> : null}
        </fieldset>
        <TextField label="Largest quantity of one signal" inputMode="decimal" autoComplete="off" value={quantity} onChange={(event) => setQuantity(event.target.value)} error={checked ? wrong.quantity : undefined} />
        {needsStepUp(change.error) ? null : <FormError error={change.error} />}
        <div className="flex gap-2">
          <Button type="submit" variant="primary" busy={change.isPending}>
            Add it
          </Button>
          <Button onClick={onDone}>Cancel</Button>
        </div>
      </form>
      {needsStepUp(change.error) ? (
        <div className="mt-4 max-w-xl">
          <StepUpPrompt onConfirmed={() => submit()} />
        </div>
      ) : null}
    </Card>
  );
}

function PickedInstrument({ id, onRemove }: { id: string; onRemove: () => void }) {
  const instrument = useInstrument(id);
  const name = instrument.data?.symbol ?? "this instrument";
  return (
    <Button size="sm" onClick={onRemove} aria-label={`Remove ${name}`}>
      <InstrumentName id={id} /> ×
    </Button>
  );
}

function SourceCard({ source, mayAdd }: { source: Source; mayAdd: boolean }) {
  const [open, setOpen] = useState<"none" | "key" | "revoke">("none");
  const active = source.status === "ACTIVE";
  const tradingView = source.kind === "TRADINGVIEW";
  const accounts = useAccounts();
  const account = accounts.data?.find((item) => item.account_id === source.account_id);
  return (
    <Card title={source.name} aside={<Badge tone={active ? "positive" : "neutral"}>{active ? "In force" : "Revoked"}</Badge>}>
      <div className="space-y-4 text-sm">
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-[auto_1fr]">
          <Row label="Comes from">{tradingView ? "TradingView" : "A program that signs its messages"}</Row>
          <Row label="Account">{account?.name ?? "Another account"}</Row>
          <Row label="Instruments">{source.instruments.map((item) => `${item.symbol} (${item.venue})${item.tradingview_symbol ? `, on TradingView ${item.tradingview_symbol}` : ""}`).join(", ")}</Row>
          <Row label="Largest quantity">
            <span className="num">{formatQuantity(source.max_quantity)}</span>
          </Row>
          <Row label="Signals a minute">
            <span className="num">{source.max_per_minute}</span> at most
          </Row>
        </dl>
        {active ? tradingView ? <ForTheAlert source={source} /> : <ForTheProgram source={source} /> : <p>Ended {formatDateTime(source.revoked_at ?? source.created_at)}. Nothing it sends is taken.</p>}
        <Sent source={source} nothing={tradingView ? "Nothing yet. An alert that is sent to a wrong address is not listed." : "Nothing yet. A message with a wrong signature is refused at the door and is not listed."} />
        {active && open === "none" ? (
          <div className="flex flex-wrap gap-2">
            {mayAdd && !tradingView ? (
              <Button size="sm" onClick={() => setOpen("key")}>
                Change the key
              </Button>
            ) : null}
            <Button size="sm" variant="danger" onClick={() => setOpen("revoke")}>
              Revoke
            </Button>
          </div>
        ) : null}
        {active && open === "key" ? <NewKey sourceId={source.source_id} onDone={() => setOpen("none")} /> : null}
        {active && open === "revoke" ? <Revoke source={source} onDone={() => setOpen("none")} /> : null}
      </div>
    </Card>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-fg-muted">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

/** What whoever runs the program needs, to put into its settings. None of it is secret. */
function ForTheProgram({ source }: { source: Source }) {
  return (
    <details className="rounded-lg border border-line p-3">
      <summary className="cursor-pointer font-medium">Settings for the program</summary>
      <dl className="mt-3 grid gap-x-6 gap-y-2 sm:grid-cols-[auto_1fr]">
        <Row label="provider_id">
          <code className="break-all">{source.source_id}</code>
        </Row>
        {source.keys.map((key) => (
          <Row key={key.key_id} label="key_id">
            <code className="break-all">{key.key_id}</code>
            <span className="block text-xs text-fg-muted">
              {key.public_key.slice(0, 8)}… {key.ends_at ? `ends ${formatDateTime(key.ends_at)}` : "no end set"}
            </span>
          </Row>
        ))}
        <Row label="account_scope_ref">
          <code className="break-all">{source.account_id}</code>
        </Row>
        {source.strategies.map((item) => (
          <Row key={item.strategy_ref} label="strategy_ref">
            <code className="break-all">{item.strategy_ref}</code>
          </Row>
        ))}
        {source.instruments.map((item) => (
          <Row key={item.instrument_id} label={`instrument_id, ${item.symbol}`}>
            <code className="break-all">{item.instrument_id}</code>
          </Row>
        ))}
      </dl>
    </details>
  );
}

/** The text for new alerts. The address is not here: it was shown once. */
function ForTheAlert({ source }: { source: Source }) {
  return (
    <details className="rounded-lg border border-line p-3">
      <summary className="cursor-pointer font-medium">Message for a new alert</summary>
      <div className="mt-3 space-y-4">
        <AlertMessage quantity={source.max_quantity} />
        <p className="text-fg-muted">The webhook URL was shown once, when you connected TradingView. If you no longer have it, revoke this source and connect TradingView again.</p>
      </div>
    </details>
  );
}

function Sent({ source, nothing }: { source: Source; nothing: string }) {
  const signals = useSignals(source.source_id);
  const symbolOf = (id: string | undefined) => source.instruments.find((item) => item.instrument_id === id)?.symbol;
  return (
    <section aria-label="What it sent">
      <h3 className="mb-2 font-medium">What it sent</h3>
      {signals.isPending ? (
        <Loading rows={2} label="Loading its signals" />
      ) : signals.isError ? (
        <Failure error={signals.error} onRetry={() => void signals.refetch()} what="its signals" />
      ) : signals.data.length === 0 ? (
        <p className="text-fg-muted">{nothing}</p>
      ) : (
        <ul className="divide-y divide-line">
          {signals.data.map((signal) => (
            <li key={signal.signal_id} className="space-y-1 py-2">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <Badge tone={TONE[signal.status]}>{SIGNAL_STATUS[signal.status]}</Badge>
                <span className="font-medium break-all">{signal.external_id}</span>
                <span className="num text-fg-muted">{formatDateTime(signal.received_at)}</span>
              </div>
              {signal.status === "ACCEPTED_AS_CANDIDATE" ? (
                <p>
                  {signal.side ? SIDE[signal.side] : null} {signal.quantity ? formatQuantity(signal.quantity) : null} {symbolOf(signal.instrument_id)}. The rules say: {signal.decision_code ? DECISION[signal.decision_code] : "not known"}.{" "}
                  {signal.candidate_id ? (
                    <Link href={`/strategies/opportunities/${signal.candidate_id}`} className="font-medium text-accent-text hover:underline">
                      See why
                    </Link>
                  ) : null}
                </p>
              ) : (
                <p>{signal.detail}</p>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function NewKey({ sourceId, onDone }: { sourceId: string; onDone: () => void }) {
  const [publicKey, setPublicKey] = useState("");
  const [overlap, setOverlap] = useState("24");
  const { change, send } = useChange(onDone);
  const valid = PUBLIC_KEY.test(publicKey.trim());
  const submit = () => send({ change: "key", sourceId, body: { public_key: publicKey.trim(), overlap_hours: Number(overlap) } });
  return (
    <div className="space-y-3 rounded-lg border border-line p-3">
      <TextField label="New public key" hint={KEY_HINT} autoComplete="off" spellCheck={false} maxLength={60} value={publicKey} onChange={(event) => setPublicKey(event.target.value)} />
      <SelectField label="The earlier key ends" value={overlap} onChange={(event) => setOverlap(event.target.value)}>
        <option value="0">Now</option>
        <option value="1">In one hour</option>
        <option value="24">In one day</option>
        <option value="168">In seven days</option>
      </SelectField>
      {needsStepUp(change.error) ? <StepUpPrompt onConfirmed={submit} /> : <FormError error={change.error} />}
      <div className="flex gap-2">
        <Button size="sm" variant="primary" disabled={!valid} busy={change.isPending} onClick={submit}>
          Use this key
        </Button>
        <Button size="sm" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function Revoke({ source, onDone }: { source: Source; onDone: () => void }) {
  const { change, send } = useChange(onDone);
  return (
    <div className="space-y-3 rounded-lg border border-line p-3">
      <p>Nothing more is taken from {source.name}, from this moment. This cannot be undone. What it sent before stays listed.</p>
      <FormError error={change.error} />
      <div className="flex gap-2">
        <Button size="sm" variant="danger" busy={change.isPending} onClick={() => send({ change: "revoke", sourceId: source.source_id })}>
          Revoke it
        </Button>
        <Button size="sm" onClick={onDone}>
          Keep it
        </Button>
      </div>
    </div>
  );
}
