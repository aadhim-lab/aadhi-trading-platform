"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useAccount } from "@/components/shell/account-context";
import { Badge, SimulatedBadge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { SelectField } from "@/components/ui/field";
import { MoneyText } from "@/components/ui/money";
import { PageHeader } from "@/components/ui/page";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { isProblem } from "@/lib/api";
import { ABSENCE, COST_COMPONENT, COVERAGE_REASON, DECISION, SCENARIO, SIDE, SIZE_BREACH, SOMETIMES_COST, copy, ideaField, reasonText } from "@/lib/copy";
import { formatDateTime, formatQuantity } from "@/lib/format";
import { useOpportunities, useOpportunity, useOpportunitySnapshot } from "@/lib/queries";
import { EnterRate, RATE_ORIGIN } from "./fx-rates";
import { InstrumentName } from "./instrument-name";
import { BackToStrategies } from "./strategy-builder";

type Candidate = Schemas["OpportunityCandidate"];
type DecisionCode = Schemas["DecisionCode"];

const TONE: Partial<Record<DecisionCode, Tone>> = { REJECTED: "negative", EXPIRED: "warning", REVIEW: "warning" };
/** The outcomes an evaluated idea can have. A proposal is not an approval: risk decides later. */
const OUTCOMES = ["PROPOSED", "NO_TRADE", "REJECTED", "EXPIRED"] as const satisfies readonly DecisionCode[];

function Estimate({ value }: { value: Schemas["Money"] | null | undefined }) {
  return value ? <MoneyText value={value} /> : <span className="text-fg-muted">Not worked out</span>;
}

function Instruments({ candidate }: { candidate: Candidate }) {
  return (
    <span className="flex flex-wrap gap-x-2">
      {candidate.instrument_ids.map((id) => (
        <InstrumentName key={id} id={id} />
      ))}
    </span>
  );
}

const COLUMNS: ReadonlyArray<Column<Candidate>> = [
  {
    key: "when",
    header: "When",
    primary: true,
    cell: (item) => (
      <Link href={`/strategies/opportunities/${item.candidate_id}`} className="num font-semibold text-accent-text hover:underline">
        {formatDateTime(item.observation_time)}
      </Link>
    ),
  },
  {
    key: "instrument",
    header: "Instrument",
    cell: (item) => (
      <>
        <Instruments candidate={item} />
        <SharingNotice text={item.sharing_notice} className="mt-1" />
      </>
    ),
  },
  { key: "side", header: "Side", cell: (item) => (item.side ? SIDE[item.side] : "Not given") },
  {
    key: "decision",
    header: "Decision",
    cell: (item) => <Badge tone={TONE[item.decision_code] ?? "neutral"}>{DECISION[item.decision_code]}</Badge>,
  },
  {
    key: "reason",
    header: "Reason",
    cell: (item) => (item.decision_code === "PROPOSED" ? "Sent to the risk check" : reasonText(item.decision_reason)),
  },
  { key: "edge", header: "Cautious estimate after costs", numeric: true, cell: (item) => <Estimate value={item.conservative_net_edge} /> },
];

export function OpportunitiesScreen() {
  const { account, isLoading, error, retry } = useAccount();
  return (
    <>
      <BackToStrategies />
      <PageHeader title={copy.opportunities}>
        <span>Trades that strategies put forward and what the checks decided, including every one declined.</span>
        <SimulatedBadge />
      </PageHeader>
      {isLoading ? (
        <Loading rows={6} label="Loading the account" />
      ) : error ? (
        <Failure error={error} onRetry={retry} what="accounts" />
      ) : account ? (
        <OpportunityList key={account.account_id} accountId={account.account_id} />
      ) : (
        <Card>
          <Empty title="You have no account yet">Opportunities belong to an account.</Empty>
        </Card>
      )}
    </>
  );
}

function OpportunityList({ accountId }: { accountId: string }) {
  const [decision, setDecision] = useState<DecisionCode | "">("");
  const list = useOpportunities(accountId, decision);
  const rows = list.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <div className="space-y-4">
      <div className="max-w-xs">
        <SelectField label="Decision" value={decision} onChange={(event) => setDecision(OUTCOMES.find((code) => code === event.target.value) ?? "")}>
          <option value="">All</option>
          {OUTCOMES.map((code) => (
            <option key={code} value={code}>
              {DECISION[code]}
            </option>
          ))}
        </SelectField>
      </div>
      <Card flush>
        {list.isPending ? (
          <Loading label="Loading opportunities" />
        ) : list.isError ? (
          <Failure error={list.error} onRetry={() => void list.refetch()} what="opportunities" />
        ) : rows.length === 0 ? (
          <Empty title={decision ? "Nothing with this decision" : "Nothing put forward yet"}>
            {decision ? "Choose another decision to see more." : "They appear here once a strategy runs on this account."}
          </Empty>
        ) : (
          <DataList caption="Opportunities" columns={COLUMNS} rows={rows} rowKey={(row) => row.candidate_id} />
        )}
      </Card>
      {rows.length > 0 ? (
        <p className="text-xs text-fg-muted">The amounts are estimates made before any trade. They are not results and not a promise.</p>
      ) : null}
      {list.hasNextPage ? (
        <div className="flex justify-center">
          <Button busy={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
            Show more
          </Button>
        </div>
      ) : null}
    </div>
  );
}

export function OpportunityScreen({ candidateId }: { candidateId: string }) {
  const query = useOpportunity(candidateId);
  const back = (
    <Link
      href="/strategies/opportunities"
      className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0"
    >
      <ArrowLeft aria-hidden="true" className="size-4" />
      {copy.opportunities}
    </Link>
  );
  if (query.isPending) {
    return (
      <>
        {back}
        <Loading rows={6} label="Loading the opportunity" />
      </>
    );
  }
  if (query.isError) {
    return (
      <>
        {back}
        <Failure error={query.error} onRetry={() => void query.refetch()} what="this opportunity" />
      </>
    );
  }
  const { candidate, attestation, plain_reason: reason, simulated, sharing_notice: notice } = query.data;
  const reasons = (candidate.reason_codes ?? []).filter((code) => code !== "OK");
  const absences = candidate.absences ?? [];
  const breaches = candidate.size_breaches ?? [];
  const empty = query.data.empty_fields ?? [];
  return (
    <>
      {back}
      <PageHeader title="Opportunity">
        <Instruments candidate={candidate} />
        <Badge tone={TONE[candidate.decision_code] ?? "neutral"}>{DECISION[candidate.decision_code]}</Badge>
        {simulated ? <SimulatedBadge /> : null}
      </PageHeader>
      <SharingNotice text={notice ?? candidate.sharing_notice} className="mb-4" />
      <div className="grid items-start gap-4 lg:grid-cols-2">
        <Card title="What was decided">
          <div className="space-y-3 text-sm">
            <p>{candidate.decision_code === "PROPOSED" ? reason : `${DECISION[candidate.decision_code]}.`}</p>
            {reasons.length > 0 ? (
              <ul className="list-disc space-y-1 pl-5">
                {reasons.map((code) => (
                  <li key={code}>{reasonText(code)}</li>
                ))}
              </ul>
            ) : null}
            {breaches.length > 0 ? (
              <div>
                <p className="font-medium">Why an order of this size cannot be placed</p>
                <ul className="list-disc space-y-1 pl-5">
                  {breaches.map((breach) => (
                    <li key={breach}>{SIZE_BREACH[breach]}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {absences.length > 0 ? (
              <div className="rounded-lg bg-warning-soft px-3 py-2 text-warning">
                <p className="font-medium">Missing when it was decided</p>
                <ul className="list-disc pl-5">
                  {absences.map((absence) => (
                    <li key={absence.field}>
                      {ideaField(absence.field)}: {ABSENCE[absence.reason]}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            <ConversionProblem candidate={candidate} />
            <Link href={`/decisions/${candidate.decision_id}`} className="inline-block font-medium text-accent-text hover:underline">
              See the signed decision record
            </Link>
          </div>
        </Card>
        <Card title="Estimate before the trade">
          <dl className="space-y-2 text-sm">
            <Row label="Expected before costs">
              <Estimate value={candidate.gross_edge} />
            </Row>
            <Costs breakdown={candidate.cost_breakdown} />
            <Row label="Expected after costs">
              <Estimate value={candidate.net_edge} />
            </Row>
            <Row label="After allowing for uncertainty">
              <Estimate value={candidate.conservative_net_edge} />
            </Row>
            <Row label="Least that is accepted">
              <Estimate value={candidate.threshold} />
            </Row>
          </dl>
          <Coverage items={candidate.cost_coverage ?? []} currency={candidate.cost_breakdown?.currency} />
          <p className="mt-3 text-xs text-fg-muted">An estimate, not a result and not a promise.</p>
        </Card>
        {candidate.opportunity_score ? <Scenarios score={candidate.opportunity_score} /> : null}
        <Card title="What it was based on">
          <dl className="space-y-2 text-sm">
            <Row label="Side">{candidate.side ? SIDE[candidate.side] : "Not given"}</Row>
            <Row label="Quantity">{candidate.quantity ? formatQuantity(candidate.quantity) : "Not given"}</Row>
            <Row label="Middle price">{candidate.reference_price ? formatQuantity(candidate.reference_price) : "Not known"}</Row>
            {candidate.forecast_range ? (
              <Row label="Forecast price">
                {`${formatQuantity(candidate.forecast_range.expected)} (${formatQuantity(candidate.forecast_range.low)} to ${formatQuantity(candidate.forecast_range.high)})`}
              </Row>
            ) : null}
            <Conversion candidate={candidate} />
            <Row label="Confidence, from 0 to 1">{candidate.confidence ? formatQuantity(candidate.confidence) : "Not given"}</Row>
            <Row label="Seen at">{formatDateTime(candidate.observation_time)}</Row>
            <Row label="Valid until">{formatDateTime(candidate.expiry_time)}</Row>
            <Row label="Strategy version">
              <span className="break-all">{candidate.strategy_version}</span>
            </Row>
          </dl>
          {empty.length > 0 ? (
            <details className="mt-3 text-sm">
              <summary className="cursor-pointer font-medium text-accent-text">What this record does not have, and why</summary>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-fg-muted">
                {empty.map((absence) => (
                  <li key={absence.field}>
                    {ideaField(absence.field)}: {ABSENCE[absence.reason]}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </Card>
        <Card title="Second check">
          {attestation ? (
            <div className="space-y-2 text-sm">
              <p>
                {attestation.result === "ATTESTED"
                  ? "A separate check went through the same evidence and agreed with the decision."
                  : "A separate check did not agree with the decision."}
              </p>
              <p className="text-xs text-fg-muted">
                Checked <span className="num">{formatDateTime(attestation.attested_at)}</span>. This does not approve the trade; the risk check decides that.
              </p>
            </div>
          ) : (
            <p className="text-sm">No second check was recorded.</p>
          )}
        </Card>
        <FrozenCopy candidateId={candidateId} />
      </div>
    </>
  );
}

/** What the decision was based on, as it was kept at that moment, and whether it is still the same. */
function FrozenCopy({ candidateId }: { candidateId: string }) {
  const query = useOpportunitySnapshot(candidateId);
  if (query.isPending) {
    return (
      <Card title="The copy that was kept">
        <Loading rows={3} label="Checking the copy" />
      </Card>
    );
  }
  if (query.isError) {
    return (
      <Card title="The copy that was kept">
        {isProblem(query.error, "NOT_FOUND") ? (
          <p className="text-sm">No copy was kept. This was decided before copies were made.</p>
        ) : (
          <Failure error={query.error} onRetry={() => void query.refetch()} what="the copy" />
        )}
      </Card>
    );
  }
  const { snapshot, tested_trades: trades, checks, intact, sharing_notice: notice, simulated } = query.data;
  return (
    <Card title="The copy that was kept">
      <div className="space-y-3 text-sm">
        <p>
          {intact
            ? "Everything the decision was based on was kept before it was made. It was checked just now against the signed record and has not changed."
            : "The copy does not match the signed record. Do not rely on it."}
        </p>
        <SharingNotice text={notice} />
        {intact ? null : (
          <ul className="list-disc space-y-1 rounded-lg bg-negative-soft px-3 py-2 pl-8 text-negative">
            {checks
              .filter((check) => check.result === "FAILED")
              .map((check) => (
                <li key={check.name}>{check.detail}</li>
              ))}
          </ul>
        )}
        <dl className="space-y-2">
          <Row label="Kept at">{formatDateTime(snapshot.known_at)}</Row>
          <Row label="Tested trades behind the forecast">{trades ? trades.trades.length : "None. The forecast came with the idea."}</Row>
          <Row label="Rules that decided">{String(snapshot.policy.version)}</Row>
          <Row label="Cost rates">{snapshot.cost_schedule_version ?? "None for this market"}</Row>
        </dl>
        {simulated ? <SimulatedBadge /> : null}
      </div>
    </Card>
  );
}

function Row({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-line pb-2 last:border-0">
      <dt className="text-fg-muted">{label}</dt>
      <dd className="num text-right font-medium">{children}</dd>
    </div>
  );
}

/** The idea is in one currency and the account settles in another. */
function currencies({ currency, settlement_currency: base }: Candidate): { from: string; base: string } | null {
  return currency && base && currency !== base ? { from: currency, base } : null;
}

/** The person can put this right, so it is said here and not only in the list of what was missing. */
function ConversionProblem({ candidate }: { candidate: Candidate }) {
  const pair = currencies(candidate);
  const missing = (candidate.absences ?? []).some((absence) => absence.field === "fx_quote");
  if (!pair || (!missing && !candidate.fx_quote?.stale)) return null;
  return (
    <div className="space-y-2">
      <p>
        This trade is in {pair.from} and the account settles in {pair.base}.{" "}
        {missing ? "No rate between them had been entered, so the costs could not be worked out." : "The rate entered for them was too old to decide on."}
      </p>
      <EnterRate accountId={candidate.account_scope} from={pair.from} base={pair.base} />
    </div>
  );
}

function Conversion({ candidate }: { candidate: Candidate }) {
  const pair = currencies(candidate);
  const quote = candidate.fx_quote;
  if (!pair || !quote) return null;
  const rate = quote.bid === quote.ask ? formatQuantity(quote.bid) : `${formatQuantity(quote.bid)} to ${formatQuantity(quote.ask)}`;
  return (
    <Row label="Exchange rate used">
      1 {pair.from} = {rate} {pair.base}
      {quote.origin ? <span className="block text-xs font-normal text-fg-muted">{RATE_ORIGIN[quote.origin]}</span> : null}
      {quote.stale ? <span className="block text-xs text-warning">Out of date</span> : null}
    </Row>
  );
}

/** For each cost that only some trades have: what it came to, or why it does not apply. */
function Coverage({ items, currency }: { items: ReadonlyArray<Schemas["CostCoverage"]>; currency: string | undefined }) {
  if (items.length === 0 || !currency) return null;
  return (
    <details className="mt-3 text-sm">
      <summary className="cursor-pointer font-medium text-accent-text">Costs that only some trades have</summary>
      <p className="mt-2 text-xs text-fg-muted">These amounts are already in the total above.</p>
      <dl className="mt-2 space-y-2">
        {items.map((item) => (
          <Row
            key={item.component}
            label={
              <>
                {SOMETIMES_COST[item.component]}
                <span className="block text-xs">{COVERAGE_REASON[item.reason]}</span>
              </>
            }
          >
            {item.applies ? <MoneyText value={{ amount: item.amount, currency }} /> : <span className="font-normal text-fg-muted">Does not apply</span>}
          </Row>
        ))}
      </dl>
    </details>
  );
}

/** What would be left at three points of the forecast. The service's statement always stays with the figures. */
function Scenarios({ score }: { score: Schemas["OpportunityScore"] }) {
  return (
    <Card title="At three prices of the forecast">
      <p className="mb-3 text-sm">{score.statement}</p>
      <dl className="space-y-2 text-sm">
        {score.scenarios.map((scenario) => (
          <Row
            key={scenario.name}
            label={
              <>
                {SCENARIO[scenario.name]}
                <span className="num block text-xs">Price {formatQuantity(scenario.price)}</span>
              </>
            }
          >
            <MoneyText value={scenario.net_edge} />
          </Row>
        ))}
        <Row label="Unused share of the liquidity limit, from 0 to 1">{formatQuantity(score.liquidity_headroom)}</Row>
        <Row label="Score for comparing ideas">{formatQuantity(score.score)}</Row>
      </dl>
      <p className="mt-3 text-xs text-fg-muted">The amounts are estimates after all costs.</p>
    </Card>
  );
}

/** Each charge that was estimated, then their total. A charge that was not sent is not shown as zero. */
function Costs({ breakdown }: { breakdown: Schemas["CostBreakdown"] | null | undefined }) {
  if (!breakdown) return <Row label="Costs">Not worked out</Row>;
  const { currency } = breakdown;
  return (
    <>
      {(Object.keys(COST_COMPONENT) as Array<keyof typeof COST_COMPONENT>).map((name) => {
        const amount = breakdown[name];
        return amount ? (
          <Row key={name} label={COST_COMPONENT[name]}>
            <MoneyText value={{ amount, currency }} />
          </Row>
        ) : null;
      })}
      <Row label="All costs">
        <MoneyText value={{ amount: breakdown.total, currency }} />
      </Row>
    </>
  );
}
