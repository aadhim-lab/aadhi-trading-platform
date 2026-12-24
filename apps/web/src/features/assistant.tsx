"use client";

import type { Schemas } from "@aadhi/contracts";
import type { Route } from "next";
import Link from "next/link";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextAreaField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { ASSISTANT_AGENT, ASSISTANT_STATEMENT, ASSISTANT_STATUS, ASSISTANT_WITHHELD, SIDE, copy, humanize, readable } from "@/lib/copy";
import { formatDateTime, formatQuantity, shorten } from "@/lib/format";
import { useAskAssistant, useAssistantAgents, useAssistantUsage, useMe, useOrders } from "@/lib/queries";
import { seesAssistantUsage } from "@/lib/roles";
import { InstrumentName } from "./instrument-name";
import { InstrumentPicker } from "./order-ticket";

type Run = Schemas["AssistantRun"];
type Agent = Schemas["AssistantAgent"];
type Source = Schemas["AssistantSource"];
type Statement = Schemas["AssistantStatement"];
type AgentId = Schemas["AssistantAgentId"];

export function AssistantScreen({ decisionId = null }: { decisionId?: string | null }) {
  const agents = useAssistantAgents();
  const me = useMe();
  return (
    <>
      <PageHeader title={copy.assistant}>
        <span>It reads your records and says what they show, with the source of each sentence. It cannot trade or change a setting.</span>
      </PageHeader>
      {agents.isPending ? (
        <Loading rows={5} label="Loading the assistant" />
      ) : agents.isError ? (
        <Failure error={agents.error} onRetry={() => void agents.refetch()} what="the assistant" />
      ) : (
        <Ask agents={agents.data.items} status={agents.data.status} decisionId={decisionId} showUsage={me.data ? seesAssistantUsage(me.data.membership.roles) : false} />
      )}
    </>
  );
}

function Ask({
  agents,
  status,
  decisionId,
  showUsage,
}: {
  agents: readonly Agent[];
  status: Schemas["AssistantStatus"];
  decisionId: string | null;
  showUsage: boolean;
}) {
  const { account } = useAccount();
  const [agentId, setAgentId] = useState<AgentId>(() => (decisionId ? "SUPPORT_EXPLAINER" : (agents[0]?.agent_id ?? "ORCHESTRATOR")));
  const [instrumentId, setInstrumentId] = useState<string | null>(null);
  const [decision, setDecision] = useState(decisionId ?? "");
  const [question, setQuestion] = useState("");
  const ask = useAskAssistant();
  const { keyFor, reset } = useIdempotencyKey();
  const agent = agents.find((item) => item.agent_id === agentId) ?? agents[0];
  if (!agent) return <Empty title="Nothing can be asked now" />;

  const subject: Partial<Schemas["AssistantRunRequest"]> | null =
    agent.subject === "ACCOUNT"
      ? account
        ? { account_id: account.account_id }
        : null
      : agent.subject === "INSTRUMENT"
        ? instrumentId
          ? { instrument_id: instrumentId }
          : null
        : decision
          ? { decision_id: decision }
          : null;

  function send(id: AgentId, about: Partial<Schemas["AssistantRunRequest"]>) {
    const body: Schemas["AssistantRunRequest"] = { agent_id: id, ...about, ...(status.external_calls_enabled && question.trim() ? { question: question.trim() } : {}) };
    // Asked again after an answer, the records may have changed, so it is a new run.
    ask.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  }

  return (
    <div className="grid items-start gap-4 xl:grid-cols-[22rem_minmax(0,1fr)] xl:grid-rows-[auto_1fr]">
      <Card title="What do you want to know?">
        <form
          className="space-y-4"
          noValidate
          onSubmit={(event: FormEvent) => {
            event.preventDefault();
            if (subject) send(agent.agent_id, subject);
          }}
        >
          <SelectField label="Topic" value={agent.agent_id} onChange={(event) => setAgentId(event.target.value as AgentId)}>
            {agents.map((item) => (
              <option key={item.agent_id} value={item.agent_id}>
                {ASSISTANT_AGENT[item.agent_id]}
              </option>
            ))}
          </SelectField>
          {agent.subject === "ACCOUNT" ? (
            <p className="text-sm text-fg-muted">{account ? `About ${account.name}. Choose another account at the top of the page.` : "You have no account to ask about yet."}</p>
          ) : agent.subject === "INSTRUMENT" ? (
            instrumentId ? (
              <div className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2 text-sm">
                <InstrumentName id={instrumentId} />
                <Button size="sm" variant="ghost" onClick={() => setInstrumentId(null)}>
                  Change
                </Button>
              </div>
            ) : (
              <InstrumentPicker onPick={setInstrumentId} />
            )
          ) : (
            <DecisionPicker accountId={account?.account_id ?? null} value={decision} onChange={setDecision} />
          )}
          {status.external_calls_enabled ? (
            <TextAreaField label="Your question (optional)" maxLength={1000} value={question} onChange={(event) => setQuestion(event.target.value)} />
          ) : null}
          <FormError error={ask.error} />
          <Button type="submit" variant="primary" className="w-full" busy={ask.isPending} disabled={!subject}>
            Look into it
          </Button>
        </form>
      </Card>
      <div aria-live="polite" className="min-w-0 xl:row-span-2">
        {ask.isPending ? (
          <Card>
            <Loading rows={5} label="Reading the records" />
          </Card>
        ) : ask.data ? (
          <Answer
            key={ask.data.run_id}
            run={ask.data}
            onAsk={(id) => {
              setAgentId(id);
              // A plan only names agents that work on the same account.
              if (ask.data.account_id) send(id, { account_id: ask.data.account_id });
            }}
          />
        ) : (
          <Card>
            <Empty title="No answer yet">Choose a topic. Every sentence comes with the record it rests on.</Empty>
          </Card>
        )}
      </div>
      <div className="space-y-4">
        <Card title="Who answers">
          <p className="text-sm font-medium">{status.external_calls_enabled ? `An outside AI model: ${status.model}` : "Fixed rules on this platform. No AI model is connected."}</p>
          <p className="mt-1 text-sm text-fg-muted">{status.reason}</p>
        </Card>
        {showUsage ? <UsageCard /> : null}
      </div>
    </div>
  );
}

/** The decisions behind recent orders, or the one the person came from. */
function DecisionPicker({ accountId, value, onChange }: { accountId: string | null; value: string; onChange: (id: string) => void }) {
  const orders = useOrders(accountId);
  if (orders.isPending && accountId) return <Loading rows={1} label="Loading recent decisions" />;
  if (orders.isError) return <Failure error={orders.error} onRetry={() => void orders.refetch()} what="recent decisions" />;
  const rows = (orders.data ?? []).filter((order) => order.intent.decision_id).slice(0, 25);
  const listed = rows.some((order) => order.intent.decision_id === value);
  if (rows.length === 0 && !value) return <p className="text-sm text-fg-muted">This account has no orders yet, so there is no decision to explain.</p>;
  return (
    <SelectField label="Decision" value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">Choose one</option>
      {value && !listed ? <option value={value}>The decision you came from ({shorten(value)})</option> : null}
      {rows.map((order) => (
        <option key={order.order_id} value={order.intent.decision_id!}>
          {SIDE[order.intent.side]} {formatQuantity(order.intent.quantity)}, {formatDateTime(order.created_at)}
        </option>
      ))}
    </SelectField>
  );
}

const ISO_TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$/;

function titleOf(source: Source): string {
  const title = readable(source.title);
  return title.charAt(0).toUpperCase() + title.slice(1);
}

const TONE: Partial<Record<Statement["kind"], Tone>> = { WARNING: "warning", EXCEPTION_TICKET: "negative", ESCALATION_SUGGESTION: "warning" };

/** The screen that shows a record. The path the service gives is for software, so it is never a link. */
function screenOf(source: Source): Route | null {
  const last = source.link.split("/").filter(Boolean);
  switch (source.operation) {
    case "getAccount":
      return "/accounts";
    case "getRiskPolicy":
    case "listHalts":
    case "listRiskEvents":
      return "/risk";
    case "listOrders":
      return "/trade";
    case "getPortfolio":
      return "/portfolio";
    case "listOpportunities":
      return "/strategies/opportunities" as Route;
    case "getInstrument": {
      const id = last.find((part) => /^ins_[0-9a-z]{26}$/.test(part));
      return id ? (`/markets/${id}` as Route) : null;
    }
    case "getDecisionTimeline": {
      const id = last.find((part) => /^dec_[0-9a-z]{26}$/.test(part));
      return id ? (`/decisions/${id}` as Route) : null;
    }
    default:
      return null;
  }
}

function Answer({ run, onAsk }: { run: Run; onAsk: (agent: AgentId) => void }) {
  const prefix = useId();
  const [open, setOpen] = useState<string | null>(null);
  const failed = run.status !== "COMPLETED";
  return (
    <div className="space-y-4">
      <Card title={ASSISTANT_AGENT[run.agent_id]} aside={run.simulated ? <SimulatedBadge /> : null}>
        {failed ? (
          <div className="text-sm">
            <p className="font-medium">{ASSISTANT_STATUS[run.status]}</p>
            {run.status_detail ? <p className="mt-1 text-fg-muted">{run.status_detail}</p> : null}
          </div>
        ) : run.statements.length === 0 ? (
          <p className="text-sm">The records hold nothing to say on this topic.</p>
        ) : (
          <ul aria-label="What the records show" className="divide-y divide-line">
            {run.statements.map((statement, index) => {
              const unverified = statement.basis !== "SOURCED" || statement.source_ids.length === 0;
              return (
                <li key={index} className="space-y-1.5 py-3 text-sm first:pt-0 last:pb-0">
                  <p className="flex flex-wrap gap-2">
                    <Badge tone={TONE[statement.kind] ?? "neutral"}>{ASSISTANT_STATEMENT[statement.kind]}</Badge>
                    {unverified ? <Badge tone="warning">Unverified</Badge> : null}
                  </p>
                  <p className="break-words">{readable(statement.text)}</p>
                  {unverified ? (
                    <p className="text-xs text-fg-muted">No record backs this. Do not rely on it.</p>
                  ) : (
                    <p className="flex flex-wrap items-center gap-1.5 text-xs text-fg-muted">
                      From
                      {statement.source_ids.map((id) => (
                        <a key={id} href={`#${prefix}-${id}`} aria-label={`Source ${id}`} onClick={() => setOpen(id)} className="inline-flex min-h-6 items-center rounded px-1.5 font-medium text-accent-text underline">
                          {id}
                        </a>
                      ))}
                    </p>
                  )}
                  {statement.suggested_agent && run.account_id ? (
                    <Button size="sm" onClick={() => onAsk(statement.suggested_agent!)}>
                      Ask: {ASSISTANT_AGENT[statement.suggested_agent]}
                    </Button>
                  ) : null}
                  {statement.candidate_id ? (
                    <Link href={`/strategies/opportunities/${statement.candidate_id}`} className="font-medium text-accent-text hover:underline">
                      See the opportunity
                    </Link>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
        <p className="mt-4 border-t border-line pt-3 text-xs text-fg-muted">
          {run.notice} <span className="num">{formatDateTime(run.created_at)}</span>
        </p>
      </Card>
      {run.withheld.length > 0 || run.absences.length > 0 || run.injection_suspected ? (
        <Card title="What is left out">
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {run.injection_suspected ? <li>Some text in the question or the records read like an instruction. It was not followed.</li> : null}
            {run.withheld.map((item) => (
              <li key={item.reason}>
                {item.count} {item.count === 1 ? "sentence was" : "sentences were"} not shown: {ASSISTANT_WITHHELD[item.reason]}
              </li>
            ))}
            {run.absences.map((item) => (
              <li key={item.operation}>{ASSISTANT_RECORD[item.operation] ?? humanize(item.operation)} could not be read, so nothing is said about it.</li>
            ))}
          </ul>
        </Card>
      ) : null}
      {run.sources.length > 0 ? (
        <Card title="Sources" flush>
          <ul aria-label="Sources" className="divide-y divide-line">
            {run.sources.map((source) => {
              const screen = screenOf(source);
              return (
                <li key={source.source_id} id={`${prefix}-${source.source_id}`} className="scroll-mt-20">
                  <details open={open === source.source_id} onToggle={(event) => !event.currentTarget.open && open === source.source_id && setOpen(null)}>
                    <summary className="min-h-11 cursor-pointer px-4 py-3 text-sm font-medium">
                      {source.source_id}: {titleOf(source)}
                    </summary>
                    <div className="space-y-3 px-4 pb-4 text-sm">
                      <dl className="grid gap-x-4 gap-y-1 sm:grid-cols-[auto_1fr]">
                        {source.fields.map((field, index) => (
                          <div key={index} className="contents">
                            <dt className="text-fg-muted">{humanize(field.name)}</dt>
                            <dd className="min-w-0 break-words">{ISO_TIME.test(field.value) ? formatDateTime(field.value) : field.value}</dd>
                          </div>
                        ))}
                      </dl>
                      {source.text_withheld ? <p className="text-xs text-warning">Some text in this record read like an instruction and was kept out.</p> : null}
                      <p className="text-xs text-fg-muted">
                        Read <span className="num">{formatDateTime(source.fetched_at)}</span>, fingerprint <span className="num">{shorten(source.record_sha256, 8, 6)}</span>
                      </p>
                      {screen ? (
                        <Link href={screen} className="font-medium text-accent-text hover:underline">
                          Open this record&apos;s screen
                        </Link>
                      ) : null}
                    </div>
                  </details>
                </li>
              );
            })}
          </ul>
        </Card>
      ) : null}
    </div>
  );
}

const ASSISTANT_RECORD: Record<string, string> = {
  getRiskPolicy: "The risk limits",
  listHalts: "The list of stops",
  listRiskEvents: "The refused order checks",
  listOrders: "The orders",
  getPortfolio: "The portfolio",
  listOpportunities: "The opportunities",
};

function UsageCard() {
  const usage = useAssistantUsage();
  return (
    <Card title="Use this month">
      {usage.isPending ? (
        <Loading rows={2} label="Loading use" />
      ) : usage.isError ? (
        <Failure error={usage.error} onRetry={() => void usage.refetch()} what="use" />
      ) : (
        <dl className="space-y-2 text-sm">
          <Line label="Questions asked">{usage.data.runs}</Line>
          <Line label="Tokens left">{formatQuantity(String(usage.data.tokens_remaining))}</Line>
          <Line label="Cost">{usage.data.cost ? <MoneyText value={usage.data.cost} /> : "None"}</Line>
        </dl>
      )}
    </Card>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-4">
      <dt className="text-fg-muted">{label}</dt>
      <dd className="num font-medium">{children}</dd>
    </div>
  );
}
