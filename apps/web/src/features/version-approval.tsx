"use client";

import type { Schemas } from "@aadhi/contracts";
import { useState } from "react";
import { Badge, type Tone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { TextAreaField } from "@/components/ui/field";
import { FormError } from "@/components/ui/states";
import { isProblem, useIdempotencyKey } from "@/lib/api";
import { formatDateTime, shorten } from "@/lib/format";
import { useBacktests, useDecideVersion, useEvaluations, useMe, useRollBack, useStrategyVersion } from "@/lib/queries";
import { canSetLimits } from "@/lib/roles";
import { evidenceFor } from "./evidence-card";
import { StrategyCode } from "./strategy-code";

type Strategy = Schemas["Strategy"];
type Version = Schemas["StrategyVersion"];
type Review = Schemas["StrategyVersionReview"];

export const isApproved = (version: Version | undefined) => version?.review?.status === "APPROVED" && version.review.spec_hash === version.spec_hash;

/** The approved version in force, which is the only one a new bot follows. */
export function versionInForce(strategy: Strategy): Version | undefined {
  const found = strategy.versions.find((item) => item.strategy_version_id === strategy.current_version_id);
  return isApproved(found) ? found : undefined;
}

/** A person's review of their own rules is always called that, never an independent one. */
function reviewText(review: Review, me: string | undefined): string {
  const byMe = review.decided_by === me;
  if (!review.independent) return byMe ? "Your own review, not an independent one" : "The author's own review, not an independent one";
  return byMe ? "Reviewed by you, who did not write it" : "Reviewed by a second person";
}

function state(version: Version, inForce: boolean): { text: string; tone: Tone } {
  if (inForce) return { text: "In force", tone: "positive" };
  if (isApproved(version)) return { text: "Approved", tone: "neutral" };
  if (version.review?.status === "REJECTED") return { text: "Rejected", tone: "negative" };
  return { text: "Not approved", tone: "warning" };
}

type Open = { kind: "review" | "back"; version: Version };

/** Each version with the one decision made on it. Bots follow approved versions only. */
export function ApprovalCard({ strategy }: { strategy: Strategy }) {
  const me = useMe();
  const [open, setOpen] = useState<Open | null>(null);
  const roles = me.data?.membership.roles ?? [];
  const mine = me.data?.user.user_id;
  const personal = roles.includes("RETAIL_TRADER");
  const inForce = versionInForce(strategy);
  const stopped = strategy.status === "SUSPENDED" || strategy.status === "RETIRED";
  // Saving the same rules again makes a person their author too.
  const wrote = (version: Version) => strategy.versions.some((item) => item.spec_hash === version.spec_hash && item.created_by === mine);
  const mayReview = (version: Version) => !version.review && (personal || (canSetLimits(roles) && !wrote(version)));
  const mayGoBack = strategy.created_by === mine || canSetLimits(roles);
  const waiting = strategy.versions.some((item) => !item.review && !mayReview(item));
  const close = () => setOpen(null);
  return (
    <Card title="Approval">
      <p className="mb-3 text-sm text-fg-muted">
        {inForce ? `A new bot follows version ${inForce.version}.` : "No version is approved, so no bot can run this strategy yet."} A decision covers exactly one version and is made once.
      </p>
      <ul aria-label="Versions and their approval" className="divide-y divide-line">
        {strategy.versions.toReversed().map((version) => {
          const current = version === inForce;
          const badge = state(version, current);
          return (
            <li key={version.strategy_version_id} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 py-3 text-sm first:pt-0 last:pb-0">
              <div className="min-w-0">
                <p className="flex flex-wrap items-center gap-2 font-medium">
                  Version {version.version} <Badge tone={badge.tone}>{badge.text}</Badge>
                </p>
                {version.review ? (
                  <>
                    <p className="text-xs text-fg-muted">
                      {reviewText(version.review, mine)}, <span className="num">{formatDateTime(version.review.decided_at)}</span>
                    </p>
                    {version.review.note ? <p className="mt-1 break-words">“{version.review.note}”</p> : null}
                  </>
                ) : null}
              </div>
              {mayReview(version) ? (
                <Button size="sm" onClick={() => setOpen({ kind: "review", version })}>
                  Review version {version.version}
                </Button>
              ) : isApproved(version) && !current && mayGoBack && !stopped ? (
                <Button size="sm" onClick={() => setOpen({ kind: "back", version })}>
                  Use version {version.version}
                </Button>
              ) : null}
            </li>
          );
        })}
      </ul>
      {waiting && me.data ? (
        <p className="mt-3 border-t border-line pt-3 text-sm text-fg-muted">
          A second person approves a version: a risk officer or workspace administrator who did not write it.
        </p>
      ) : null}
      <Dialog open={open?.kind === "review"} onClose={close} title={open ? `Review version ${open.version.version}` : ""}>
        {open?.kind === "review" ? <ReviewForm strategy={strategy} version={open.version} own={wrote(open.version)} stopped={stopped} onDone={close} /> : null}
      </Dialog>
      <Dialog open={open?.kind === "back"} onClose={close} title={open ? `Use version ${open.version.version}` : ""}>
        {open?.kind === "back" ? <GoBack strategy={strategy} version={open.version} onDone={close} /> : null}
      </Dialog>
    </Card>
  );
}

function ReviewForm({ strategy, version, own, stopped, onDone }: { strategy: Strategy; version: Version; own: boolean; stopped: boolean; onDone: () => void }) {
  const tests = useBacktests(strategy.strategy_id);
  const checks = useEvaluations(strategy.strategy_id);
  const detail = useStrategyVersion(version.strategy_version_id);
  const [note, setNote] = useState("");
  const decide = useDecideVersion(strategy.strategy_id);
  const { keyFor } = useIdempotencyKey();
  const evidence =
    tests.data && checks.data
      ? evidenceFor(
          version.strategy_version_id,
          checks.data.pages.flatMap((page) => page.items),
          tests.data.pages.flatMap((page) => page.items),
        )
      : undefined;
  function answer(decision: Schemas["StrategyVersionDecision"]["decision"]) {
    const body = { spec_hash: version.spec_hash, decision, ...(note.trim() ? { note: note.trim() } : {}) };
    decide.mutate({ versionId: version.strategy_version_id, body, key: keyFor([version.strategy_version_id, body]) }, { onSuccess: onDone });
  }
  return (
    <div className="space-y-4 text-sm">
      {own ? <p>You wrote these rules, so this is recorded as your own review, not an independent one.</p> : null}
      <p>
        Read the rules and the Evidence Card of version {version.version} first. Approving lets bots follow exactly these rules, with simulated money. It says nothing about what they will
        earn.
      </p>
      {detail.data?.summary ? (
        <section aria-label={`The rules of version ${version.version}`} className="rounded-lg border border-line p-3">
          {detail.data.summary}
        </section>
      ) : null}
      <StrategyCode code={detail.data?.code} />
      <dl className="space-y-2">
        <div className="flex items-baseline justify-between gap-4 border-b border-line pb-2">
          <dt className="shrink-0 text-fg-muted">Evidence</dt>
          <dd className="text-right font-medium">
            {tests.isError || checks.isError ? "Could not be read" : evidence === undefined ? "Loading…" : evidence === null ? "No finished test found" : evidence.badge.text}
          </dd>
        </div>
        <div className="flex items-baseline justify-between gap-4 border-b border-line pb-2">
          <dt className="shrink-0 text-fg-muted">Rules version</dt>
          <dd className="num text-right font-medium" title={version.spec_hash}>
            {shorten(version.spec_hash)}
          </dd>
        </div>
      </dl>
      <TextAreaField label="Note (optional)" hint="Kept with the decision." maxLength={1000} rows={3} value={note} onChange={(event) => setNote(event.target.value)} />
      <Refusal error={decide.error} />
      {stopped ? <p>This strategy is suspended, so no version of it can be approved.</p> : null}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Not now</Button>
        <Button variant="danger" disabled={decide.isPending} onClick={() => answer("REJECT")}>
          Reject
        </Button>
        <Button variant="primary" busy={decide.isPending} disabled={stopped} onClick={() => answer("APPROVE")}>
          Approve version {version.version}
        </Button>
      </div>
    </div>
  );
}

function GoBack({ strategy, version, onDone }: { strategy: Strategy; version: Version; onDone: () => void }) {
  const change = useRollBack(strategy.strategy_id);
  const { keyFor } = useIdempotencyKey();
  const body = { strategy_version_id: version.strategy_version_id, spec_hash: version.spec_hash };
  return (
    <div className="space-y-4 text-sm">
      <p>New bots follow version {version.version} from now on. A bot that exists keeps the version it was made with.</p>
      <Refusal error={change.error} />
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Not now</Button>
        <Button variant="primary" busy={change.isPending} onClick={() => change.mutate({ body, key: keyFor(body) }, { onSuccess: onDone })}>
          Use version {version.version}
        </Button>
      </div>
    </div>
  );
}

/** The server's own words: they say who can decide, and what to do next. */
function Refusal({ error }: { error: unknown }) {
  const detail = isProblem(error, "FORBIDDEN") ? error.problem.detail : undefined;
  if (!detail) return <FormError error={error} />;
  return (
    <p role="alert" className="rounded-lg bg-negative-soft px-3 py-2 font-medium text-negative">
      {detail}
    </p>
  );
}
