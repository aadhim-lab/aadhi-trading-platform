"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { SelectField, TextField } from "@/components/ui/field";
import { SharingNotice } from "@/components/ui/sharing-notice";
import { FormError } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { DECISION, reasonText } from "@/lib/copy";
import { formatMoney, formatQuantity, formatSignedMoney, isPositiveDecimal, plainDecimal } from "@/lib/format";
import { useCreateReplay, useDecisionTimeline, useReplay } from "@/lib/queries";

type Alternative = Schemas["ReplayAlternative"];
type Job = Schemas["ScenarioJob"];
type Choice = "NOTHING" | "SIZE" | "SIDE" | "HALF";

/**
 * What another choice would have decided, from what was known at the time. The figures are an
 * estimate and always stand apart from what was expected and from what happened.
 */
export function WhatIfCard({ decisionId }: { decisionId: string }) {
  const recorded = useDecisionTimeline(decisionId).data?.events[0]?.payload;
  // Only an assessed opportunity can be recalculated. A bot's record holds its order, not a forecast.
  if (typeof recorded?.policy_version === "string" && recorded.policy_version.startsWith("bot-rules@")) return null;
  const side = recorded?.side === "BUY" || recorded?.side === "SELL" ? recorded.side : null;
  return <WhatIfForm decisionId={decisionId} side={side} />;
}

function alternativeOf(choice: Choice, quantity: string, side: Schemas["Side"] | null): Alternative | null {
  switch (choice) {
    case "NOTHING":
      return { kind: "NO_TRADE" };
    case "SIZE":
      return isPositiveDecimal(quantity) ? { kind: "CHANGED_INPUTS", quantity } : null;
    case "SIDE":
      return side ? { kind: "CHANGED_INPUTS", side: side === "BUY" ? "SELL" : "BUY" } : null;
    case "HALF":
      return { kind: "CHANGED_INPUTS", expected_move_share: "0.5" };
  }
}

function WhatIfForm({ decisionId, side }: { decisionId: string; side: Schemas["Side"] | null }) {
  const create = useCreateReplay();
  const { keyFor, reset } = useIdempotencyKey();
  const latest = useReplay(create.data);
  const [choice, setChoice] = useState<Choice>("NOTHING");
  const [typed, setTyped] = useState("");
  const [asked, setAsked] = useState(false);
  const job = latest.data ?? create.data;
  const busy = create.isPending || job?.status === "QUEUED" || job?.status === "RUNNING";
  const alternative = alternativeOf(choice, plainDecimal(typed), side);

  function submit(event: FormEvent) {
    event.preventDefault();
    setAsked(true);
    if (!alternative) return;
    const body: Schemas["ReplayRequest"] = { decision_id: decisionId, replay_type: "COUNTERFACTUAL", alternative, seed: 0 };
    create.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  }

  return (
    <Card title="What if?" aside={job && !busy ? <Badge tone="warning">Hypothetical</Badge> : null}>
      <form onSubmit={submit} className="space-y-3 text-sm" noValidate>
        <p className="text-fg-muted">
          Works out what the same rules would have decided on another choice, using only what was known at that moment. It places no order.
        </p>
        <SelectField label="Instead of what was decided" value={choice} onChange={(event) => setChoice(event.target.value as Choice)}>
          <option value="NOTHING">Do nothing</option>
          <option value="SIZE">Another quantity</option>
          {side ? <option value="SIDE">{side === "BUY" ? "Sell instead of buy" : "Buy instead of sell"}</option> : null}
          <option value="HALF">Count on half of the expected move</option>
        </SelectField>
        {choice === "SIZE" ? (
          <TextField
            label="Quantity"
            inputMode="decimal"
            autoComplete="off"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            error={asked && !alternative ? "Enter a quantity above zero." : undefined}
          />
        ) : null}
        <FormError error={create.error ?? latest.error} />
        <Button type="submit" size="sm" busy={busy}>
          Work it out
        </Button>
        {job && !busy ? <Answer job={job} /> : null}
      </form>
    </Card>
  );
}

function money(value: Schemas["Money"] | null | undefined): string {
  return value ? formatSignedMoney(value).text : "Not known";
}

function Answer({ job }: { job: Job }) {
  const found = job.counterfactual;
  const { expected, hypothetical } = job.results ?? {};
  if (!found || !expected || !hypothetical?.available) {
    return (
      <div role="status" className="space-y-2">
        <p className="font-medium">This could not be worked out.</p>
        {job.detail ? <p>{job.detail}</p> : null}
      </div>
    );
  }
  const fill = found.fill_estimate;
  const rows: [string, string, string][] = [
    ["Decision of the rules", job.original_decision_code ? DECISION[job.original_decision_code] : "Not known", hypothetical.decision_code ? DECISION[hypothetical.decision_code] : "Not known"],
    ["Expected after costs", money(expected.net_edge), money(hypothetical.net_edge)],
    ["With a margin for doubt", money(expected.conservative_net_edge), money(hypothetical.conservative_net_edge)],
  ];
  return (
    <div role="status" className="space-y-3">
      <p className="font-medium">{found.decision_changed ? "The rules would have decided otherwise." : "The rules would have decided the same."}</p>
      {found.decision_changed && found.reason_codes.length > 0 ? <p>{found.reason_codes.map(reasonText).join(" ")}</p> : null}
      <SharingNotice text={job.sharing_notice} />
      <table className="w-full text-left">
        <thead className="text-fg-muted">
          <tr>
            <th scope="col" className="py-1 pr-2 font-medium">
              <span className="sr-only">Figure</span>
            </th>
            <th scope="col" className="py-1 pr-2 font-medium">Recorded then</th>
            <th scope="col" className="py-1 font-medium">Hypothetical</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([name, then, instead]) => (
            <tr key={name} className="border-t border-line align-top">
              <th scope="row" className="py-2 pr-2 font-normal text-fg-muted">{name}</th>
              <td className="num py-2 pr-2">{then}</td>
              <td className="num py-2">{instead}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {fill.requested_quantity ? (
        <>
          <p>
            Estimated costs {found.estimated_cost ? formatMoney(found.estimated_cost) : "not known"}. The forecast range after costs runs from {money(found.net_edge_low)} to {money(found.net_edge_high)}.
          </p>
          <p>
            {formatQuantity(fill.fillable_quantity ?? "0")} of {formatQuantity(fill.requested_quantity)} could have been filled at the best price. {fill.statement}
          </p>
        </>
      ) : null}
      <p>
        <strong>{found.label}.</strong> {hypothetical.statement}
      </p>
      <ul className="list-disc space-y-1 pl-5 text-fg-muted">
        {found.limits.map((limit) => (
          <li key={limit}>{limit}</li>
        ))}
      </ul>
    </div>
  );
}
