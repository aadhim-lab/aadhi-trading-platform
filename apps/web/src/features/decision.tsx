"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft, Download, ShieldCheck, TriangleAlert } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page";
import { Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import {
  DECISION,
  ORDER_STATE,
  RECORD_EVENT,
  RECORD_FORMAT,
  REPLAY_STATUS,
  SIDE,
  VERIFICATION,
  copy,
  humanize,
  reasonText,
  riskCheckText,
} from "@/lib/copy";
import { formatDateTime, formatFact, formatQuantity, shorten } from "@/lib/format";
import { useCreateExport, useCreateReplay, useDecisionPassport, useDecisionTimeline, useExport, useReplay, useStrategyVersion, useVerifyExport } from "@/lib/queries";
import { InstrumentName } from "./instrument-name";

type Event = Schemas["PassportEvent"];
type DecisionCode = Schemas["DecisionCode"];

const TONE: Partial<Record<DecisionCode, Tone>> = { APPROVED: "positive", REJECTED: "negative", EXPIRED: "warning", REVIEW: "warning" };

/** Why one order or proposal was allowed or refused, from the signed events and nothing else. */
export function DecisionScreen({ decisionId }: { decisionId: string }) {
  const query = useDecisionPassport(decisionId);
  const back = (
    <Link href="/trade" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
      <ArrowLeft aria-hidden="true" className="size-4" />
      {copy.trade}
    </Link>
  );
  if (query.isPending) {
    return (
      <>
        {back}
        <Loading rows={6} label="Loading the decision" />
      </>
    );
  }
  if (query.isError) {
    return (
      <>
        {back}
        <Failure error={query.error} onRetry={() => void query.refetch()} what="this decision" />
      </>
    );
  }
  const data = query.data;
  const manual = data.strategy_version?.startsWith("manual-order@");
  return (
    <>
      {back}
      <PageHeader title={copy.decision}>
        <Badge tone={TONE[data.decision_code] ?? "neutral"}>{DECISION[data.decision_code]}</Badge>
        {data.simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="space-y-4">
          <Card title="Why">
            <p className="text-sm">{data.plain_reason ?? data.reason_codes.map(reasonText).join(", ")}</p>
          </Card>
          <TimelineCard decisionId={decisionId} />
        </div>
        <div className="space-y-4">
          <Card title="About this decision">
            <dl className="space-y-2 text-sm">
              <Item label="Instrument">
                <InstrumentName id={data.instrument_id} />
              </Item>
              <Item label="Decided">
                <span className="num">{formatDateTime(data.decision_time_utc)}</span>
              </Item>
              <Item label="Proposed by"><ProposedBy version={data.strategy_version ?? null} /></Item>
              {data.model_version ? <Item label="Model">{data.model_version}</Item> : null}
              <Item label="Reference">
                <span className="num text-xs break-all">{data.decision_id}</span>
              </Item>
            </dl>
            <Link href={`/assistant?decision=${data.decision_id}`} className="mt-3 inline-block text-sm font-medium text-accent-text hover:underline">
              Ask the assistant to explain it
            </Link>
          </Card>
          <SignedRecordCard decisionId={decisionId} />
          {manual ? null : <ReplayCard decisionId={decisionId} />}
        </div>
      </div>
    </>
  );
}

/** Who asked for it: a person, or the rules of a strategy, by its name when it can be read. */
function ProposedBy({ version }: { version: string | null }) {
  if (!version) return "Not recorded";
  if (version.startsWith("manual-order@")) return "A person, by hand";
  if (version.startsWith("stv_")) return <StrategyName versionId={version} />;
  return <span className="break-all">{version}</span>;
}

function StrategyName({ versionId }: { versionId: string }) {
  const version = useStrategyVersion(versionId);
  if (!version.data) {
    return (
      <span className="num" title={versionId}>
        {shorten(versionId)}
      </span>
    );
  }
  return (
    <Link href={`/strategies/${version.data.strategy_id}`} className="text-accent-text hover:underline">
      {version.data.name}, version {version.data.version.version}
    </Link>
  );
}

function Item({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <dt className="shrink-0 text-fg-muted">{label}</dt>
      <dd className="min-w-0 text-right font-medium">{children}</dd>
    </div>
  );
}

function TimelineCard({ decisionId }: { decisionId: string }) {
  const timeline = useDecisionTimeline(decisionId);
  return (
    <Card title="What happened, in order" aside={timeline.data && !timeline.data.complete ? <span>More may follow</span> : null}>
      {timeline.isPending ? (
        <Loading rows={5} label="Loading what happened" />
      ) : timeline.isError ? (
        <Failure error={timeline.error} onRetry={() => void timeline.refetch()} what="what happened" />
      ) : (
        <ol className="space-y-4">
          {timeline.data.events.map((event) => (
            <li key={event.sequence} className="border-l-2 border-line pl-4 text-sm">
              <p className="flex flex-wrap items-baseline justify-between gap-x-4">
                <span className="font-medium">{RECORD_EVENT[event.event_type]}</span>
                <span className="num text-xs text-fg-muted">{formatDateTime(event.event_time)}</span>
              </p>
              <EventFacts event={event} />
              <p className="num text-xs text-fg-muted" title={event.event_hash}>
                Signed, fingerprint {shorten(event.event_hash, 8, 6)}
              </p>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}

const text = (value: unknown): string | null => (typeof value === "string" && value !== "" ? value : null);
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const reasons = (value: unknown): string =>
  list(value)
    .filter((code): code is string => typeof code === "string" && code !== "OK")
    .map(reasonText)
    .join(", ");

/** What an event says, read from its signed payload. Anything not understood is left out, never guessed. */
function EventFacts({ event }: { event: Event }) {
  const { payload } = event;
  switch (event.event_type) {
    case "CANDIDATE_ADMITTED": {
      const side = text(payload.side);
      const quantity = text(payload.quantity);
      if (!side || !quantity || !/^\d+(\.\d+)?$/.test(quantity)) return null;
      return (
        <p>
          {side in SIDE ? SIDE[side as Schemas["Side"]] : humanize(side)} <span className="num">{formatQuantity(quantity)}</span>
        </p>
      );
    }
    case "RISK_DECIDED": {
      const checks = list(payload.checks) as Array<Partial<Schemas["RiskCheck"]>>;
      const failed = checks.filter((check) => check.passed === false);
      return (
        <>
          <p>
            {payload.outcome === "APPROVED" ? "Accepted" : "Refused"}. {checks.length - failed.length} of {checks.length} checks passed.
          </p>
          {failed.length > 0 ? (
            <ul className="mt-1 space-y-1">
              {failed.map((check) => (
                <li key={check.check} className="rounded-lg bg-negative-soft px-3 py-2 text-negative">
                  <span className="font-medium">{riskCheckText(check.check ?? "")}</span>
                  {check.limit ? (
                    <span className="num block text-xs">
                      Limit {formatFact(check.limit)}, this order {formatFact(check.observed)}
                    </span>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
        </>
      );
    }
    case "DECISION_MADE": {
      const code = text(payload.decision_code);
      const why = reasons(payload.reason_codes);
      return code ? (
        <p>
          {DECISION[code as DecisionCode] ?? humanize(code)}
          {why ? `: ${why}` : ""}
        </p>
      ) : null;
    }
    case "ORDER_STATE": {
      const state = text(payload.state);
      return state ? <p>{ORDER_STATE[state as Schemas["OrderState"]] ?? humanize(state)}</p> : null;
    }
    case "ELIGIBILITY_CHECKED": {
      const status = text(payload.eligibility_status);
      const why = reasons(payload.reason_codes);
      return status ? (
        <p>
          {humanize(status)}
          {why ? `: ${why}` : ""}
        </p>
      ) : null;
    }
    case "RECONCILED":
      return <p>{payload.status === "RECONCILED" ? "The books agree." : "A difference was found and needs review."}</p>;
    case "CORRECTION": {
      const why = text(payload.reason);
      return why ? <p>{why}</p> : null;
    }
    default:
      return null;
  }
}

const FORMATS = ["JSON_MANIFEST", "PDF", "CSV"] as const;

function SignedRecordCard({ decisionId }: { decisionId: string }) {
  const create = useCreateExport(decisionId);
  const { keyFor, reset } = useIdempotencyKey();
  const exportId = create.data?.export_id ?? "";
  const file = useExport(exportId);
  const verify = useVerifyExport();
  const status = file.data?.status;

  function prepare() {
    const body = { formats: [...FORMATS] };
    verify.reset();
    create.mutate({ body, key: keyFor({ decisionId, ...body }) }, { onSuccess: reset });
  }

  const ready = status === "READY";
  return (
    <Card title="Signed record">
      <div className="space-y-3 text-sm">
        <p className="text-fg-muted">
          Every event is signed and linked to the one before it, so a later change can be detected. You can keep a copy and have it
          checked without this website.
        </p>
        <FormError error={create.error} />
        {exportId && file.isError ? <Failure error={file.error} onRetry={() => void file.refetch()} what="the copy" /> : null}
        {status === "FAILED" ? <p role="alert">The copy could not be made. Try again.</p> : null}
        {status === "EXPIRED" ? <p role="status">This copy has expired. Make a new one.</p> : null}
        {ready ? (
          <>
            <ul className="space-y-2">
              {FORMATS.filter((format) => file.data?.download_urls?.[format]).map((format) => (
                <li key={format}>
                  <a href={`/api/v1/exports/${exportId}/files/${format}`} download={fileName(decisionId, format)} className={buttonClass("secondary", "sm")}>
                    <Download aria-hidden="true" className="size-4" />
                    {RECORD_FORMAT[format]}
                  </a>
                </li>
              ))}
            </ul>
            {verify.data ? (
              <p
                role="status"
                className={
                  verify.data.valid
                    ? "flex gap-2 rounded-lg bg-positive-soft px-3 py-2 text-positive"
                    : "flex gap-2 rounded-lg bg-negative-soft px-3 py-2 font-medium text-negative"
                }
              >
                {verify.data.valid ? (
                  <ShieldCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                ) : (
                  <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                )}
                <span>
                  {VERIFICATION[verify.data.status]} {verify.data.checked_events} events checked.
                </span>
              </p>
            ) : null}
            <FormError error={verify.error} />
            <Button variant="primary" busy={verify.isPending} onClick={() => verify.mutate(exportId)}>
              Check the signatures
            </Button>
          </>
        ) : (
          <Button busy={create.isPending || (exportId !== "" && (file.isPending || status === "QUEUED"))} onClick={prepare}>
            Make a copy
          </Button>
        )}
      </div>
    </Card>
  );
}

function fileName(decisionId: string, format: Schemas["PassportExportFormat"]): string {
  return `${decisionId}.${format === "JSON_MANIFEST" ? "json" : format.toLowerCase()}`;
}

const REPLAY_TONE: Partial<Record<Schemas["ScenarioJob"]["status"], Tone>> = { MATCHED: "positive", MISMATCHED: "negative", UNVERIFIABLE: "warning", FAILED: "negative" };

/** Runs the decision again from its stored inputs. It checks the decision; it never estimates a result. */
function ReplayCard({ decisionId }: { decisionId: string }) {
  // Only an assessed opportunity can be recalculated. A bot's record holds its order, not a forecast.
  const rules = useDecisionTimeline(decisionId).data?.events[0]?.payload.policy_version;
  if (typeof rules === "string" && rules.startsWith("bot-rules@")) return null;
  return <ReplayForm decisionId={decisionId} />;
}

function ReplayForm({ decisionId }: { decisionId: string }) {
  const create = useCreateReplay();
  const { keyFor, reset } = useIdempotencyKey();
  const latest = useReplay(create.data);
  const job = latest.data ?? create.data;
  const busy = create.isPending || job?.status === "QUEUED" || job?.status === "RUNNING";
  const body: Schemas["ReplayRequest"] = { decision_id: decisionId, replay_type: "EVIDENCE", seed: 0 };
  return (
    <Card title="Check it again" aside={job ? <Badge tone={REPLAY_TONE[job.status] ?? "neutral"}>{REPLAY_STATUS[job.status]}</Badge> : null}>
      <div className="space-y-3 text-sm">
        <p className="text-fg-muted">Runs the decision again from the inputs stored at the time, to see whether the same rules give the same answer.</p>
        <FormError error={create.error ?? latest.error} />
        {job && !busy ? (
          <div role="status" className="space-y-2">
            {job.detail ? <p>{job.detail}</p> : null}
            {job.differences && job.differences.length > 0 ? <p>Did not match: {job.differences.map(humanize).join(", ")}.</p> : null}
          </div>
        ) : null}
        <Button size="sm" busy={busy} onClick={() => create.mutate({ body, key: keyFor(body) }, { onSuccess: reset })}>
          {job ? "Run it once more" : "Run it again"}
        </Button>
      </div>
    </Card>
  );
}
