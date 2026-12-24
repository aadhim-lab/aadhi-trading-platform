"use client";

import type { Schemas } from "@aadhi/contracts";
import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page";
import { Failure, Loading } from "@/components/ui/states";
import { ASSET_CLASS, MODE, copy } from "@/lib/copy";
import { useEligibility } from "@/lib/queries";

type Rule = Schemas["EligibilityRule"];

/** Modes with the same answer for the same reason are said once. */
function grouped(rules: readonly Rule[]): Rule[][] {
  const groups = new Map<string, Rule[]>();
  for (const rule of rules) {
    const key = JSON.stringify([rule.prices, rule.allowed, rule.explanation, rule.legal_review, rule.needs]);
    groups.set(key, [...(groups.get(key) ?? []), rule]);
  }
  return [...groups.values()];
}

export function EligibilityScreen() {
  const matrix = useEligibility();
  return (
    <>
      <Link href="/risk" className="mb-3 inline-flex min-h-11 items-center gap-1 text-sm font-medium text-accent-text hover:underline sm:min-h-0">
        <ArrowLeft aria-hidden="true" className="size-4" />
        {copy.risk}
      </Link>
      <PageHeader title={copy.eligibility}>
        <span>What this platform permits. It is not legal advice and says nothing about what the law allows you.</span>
      </PageHeader>
      {matrix.isPending ? (
        <Loading rows={6} label="Loading what may be traded" />
      ) : matrix.isError ? (
        <Failure error={matrix.error} onRetry={() => void matrix.refetch()} what="what may be traded" />
      ) : (
        <>
          {matrix.data.legal_review === "CONFIRMED" ? null : (
            <p className="mb-4 rounded-xl bg-warning-soft px-4 py-3 text-sm text-warning">
              Not every answer here has been confirmed by a lawyer. The open points are listed under each one.
            </p>
          )}
          <div className="grid items-start gap-4 lg:grid-cols-2">
            {[...new Set(matrix.data.items.map((rule) => rule.asset_class))].map((asset) => (
              <Card key={asset} title={ASSET_CLASS[asset]}>
                <ul className="divide-y divide-line">
                  {grouped(matrix.data.items.filter((rule) => rule.asset_class === asset)).map((rules) => (
                    <Answer key={`${rules[0]!.mode}-${rules[0]!.prices}`} rules={rules} />
                  ))}
                </ul>
              </Card>
            ))}
          </div>
        </>
      )}
    </>
  );
}

function Answer({ rules }: { rules: readonly Rule[] }) {
  const rule = rules[0]!;
  return (
    <li className="space-y-1.5 py-3 text-sm first:pt-0 last:pb-0">
      <p className="flex flex-wrap items-center gap-2">
        <span className="font-medium">
          {rules.map((item) => MODE[item.mode]).join(" and ")}, {rule.prices === "GENERATED" ? "generated prices" : "real prices"}
        </span>
        <Badge tone={rule.allowed ? "positive" : "neutral"}>{rule.allowed ? "Permitted here" : "Refused"}</Badge>
        {rule.legal_review === "CONFIRMED" ? null : <Badge tone="warning">Not confirmed by a lawyer</Badge>}
      </p>
      <p>{rule.explanation}</p>
      {rule.needs.length > 0 ? (
        <details>
          <summary className="flex min-h-11 cursor-pointer items-center text-xs font-medium text-accent-text sm:min-h-6">Open points</summary>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-xs text-fg-muted">
            {rule.needs.map((need) => (
              <li key={need}>{need}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </li>
  );
}
