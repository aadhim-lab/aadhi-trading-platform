"use client";

import type { Schemas } from "@aadhi/contracts";
import { CircleCheck, CircleHelp, Clock, Compass, TriangleAlert, type LucideIcon } from "lucide-react";
import type { Route } from "next";
import Link from "next/link";
import { useState } from "react";
import { useAccount } from "@/components/shell/account-context";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button, buttonClass } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Empty, Failure, Loading } from "@/components/ui/states";
import { cn } from "@/lib/cn";
import { copy } from "@/lib/copy";
import { useMe, useNextSteps } from "@/lib/queries";
import { canCreateAccounts, canSetLimits } from "@/lib/roles";
import { CarefulLimitsDialog } from "./careful-limits";

type Step = Schemas["NextStep"];

const KIND: Record<Step["kind"], { icon: LucideIcon; tone: string; said: string }> = {
  ACT: { icon: TriangleAlert, tone: "text-warning", said: "Needs you" },
  WAIT: { icon: Clock, tone: "text-fg-muted", said: "Nothing to do" },
  OFFER: { icon: Compass, tone: "text-accent-text", said: "You could do this" },
};

/** Where a step leads, and what its button says. A step this version does not know shows its words only. */
function placeOf(step: Step): { href: Route; label: string } | null {
  const id = step.subject_id ? encodeURIComponent(step.subject_id) : null;
  switch (step.action) {
    case "GUIDED_START":
      return { href: "/start", label: "Start with two questions" };
    case "OPEN_GUIDED_START":
      return id ? { href: `/start?plan=${id}` as Route, label: "Open the guided start" } : null;
    case "OPEN_RISK":
      return { href: "/risk", label: "Open the Risk screen" };
    case "OPEN_BOT":
      return id ? { href: `/bots/${id}` as Route, label: "Open the bot" } : null;
    case "OPEN_ORDER":
      return id ? { href: `/trade?order=${id}` as Route, label: "See why" } : null;
    case "OPEN_ORDERS":
      return { href: "/trade", label: "See orders" };
    case "OPEN_PORTFOLIO":
      return { href: "/portfolio", label: "See portfolio" };
    default:
      return null;
  }
}

function StepRow({ step, onLimits, onLeave }: { step: Step; onLimits: () => void; onLeave: () => void }) {
  const { icon: Icon, tone, said } = KIND[step.kind];
  const place = placeOf(step);
  const look = buttonClass(step.kind === "WAIT" ? "secondary" : "primary");
  return (
    <li className="flex flex-col gap-3 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex min-w-0 gap-3">
        <Icon aria-hidden="true" className={cn("mt-0.5 size-4 shrink-0", tone)} />
        <div className="min-w-0 text-sm">
          <p className="font-medium">
            <span className="sr-only">{said}: </span>
            {step.title}
          </p>
          <p className="mt-0.5 text-fg-muted">{step.text}</p>
        </div>
      </div>
      {step.action === "SET_LIMITS" ? (
        <Button variant="primary" className="shrink-0" onClick={onLimits}>
          See careful limits
        </Button>
      ) : place ? (
        <Link href={place.href} onClick={onLeave} className={cn(look, "shrink-0")}>
          {place.label}
        </Link>
      ) : null}
    </li>
  );
}

/** On a page there is nothing to close when a link is followed. */
const stay = () => {};

function StepList({ items, onLimits, onLeave = stay }: { items: readonly Step[]; onLimits: () => void; onLeave?: () => void }) {
  return (
    <ul className="divide-y divide-line">
      {items.map((step) => (
        <StepRow key={`${step.code}:${step.subject_id ?? ""}`} step={step} onLimits={onLimits} onLeave={onLeave} />
      ))}
    </ul>
  );
}

/** Part of the platform did not answer: then an empty list is not good news. */
function NotComplete() {
  return <p className="text-sm text-warning">A part of the platform did not answer just now, so there may be more to do than is shown here. It is checked again every minute.</p>;
}

/** What to do first, on Home. It says nothing when there is nothing to say. */
export function NextStepsCard({ accountId }: { accountId: string }) {
  const { account } = useAccount();
  const steps = useNextSteps(accountId);
  const [limits, setLimits] = useState(false);
  const data = steps.data;
  if (!steps.isError && (!data || (data.items.length === 0 && data.complete && !limits))) return null;
  return (
    <Card title={copy.nextSteps} className="mb-4" aside={<SimulatedBadge />}>
      {steps.isError ? (
        <Failure error={steps.error} onRetry={() => void steps.refetch()} what="what to do next" />
      ) : (
        <div className="space-y-3">
          {data!.items.length > 0 ? <StepList items={data!.items} onLimits={() => setLimits(true)} /> : null}
          {data!.complete ? null : <NotComplete />}
        </div>
      )}
      {account ? <CarefulLimitsDialog account={account} open={limits} onClose={() => setLimits(false)} /> : null}
    </Card>
  );
}

/** On every screen: a person who does not know how to go on presses this and is told. */
export function HelpButton() {
  const { account } = useAccount();
  const [open, setOpen] = useState(false);
  const [limits, setLimits] = useState(false);
  return (
    <>
      <button
        type="button"
        aria-haspopup="dialog"
        aria-label={copy.nextSteps}
        title={copy.nextSteps}
        onClick={() => setOpen(true)}
        className="inline-flex size-11 shrink-0 items-center justify-center rounded-lg text-fg-muted hover:bg-muted hover:text-fg sm:size-9"
      >
        <CircleHelp aria-hidden="true" className="size-4.5" />
      </button>
      <Dialog open={open} onClose={() => setOpen(false)} title={copy.nextSteps}>
        <Help
          accountId={account?.account_id ?? null}
          onLeave={() => setOpen(false)}
          onLimits={() => {
            setOpen(false);
            setLimits(true);
          }}
        />
      </Dialog>
      {account ? <CarefulLimitsDialog account={account} open={limits} onClose={() => setLimits(false)} /> : null}
    </>
  );
}

function Help({ accountId, onLeave, onLimits }: { accountId: string | null; onLeave: () => void; onLimits: () => void }) {
  const steps = useNextSteps(accountId);
  return (
    <div className="space-y-4">
      {steps.isPending ? (
        <Loading rows={3} label="Looking at your account" />
      ) : steps.isError ? (
        <Failure error={steps.error} onRetry={() => void steps.refetch()} what="what to do next" />
      ) : (
        <>
          {steps.data.items.length > 0 ? (
            <StepList items={steps.data.items} onLimits={onLimits} onLeave={onLeave} />
          ) : steps.data.complete ? (
            <p role="status" className="flex gap-3 text-sm">
              <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-positive" />
              Nothing is waiting for you on this account. What runs by itself goes on when you close this page.
            </p>
          ) : null}
          {steps.data.complete ? null : <NotComplete />}
        </>
      )}
      <p className="flex flex-wrap gap-x-4 gap-y-1 border-t border-line pt-3 text-sm">
        <Link href="/assistant" onClick={onLeave} className="inline-flex min-h-11 items-center font-medium text-accent-text hover:underline sm:min-h-0">
          Ask the assistant
        </Link>
        <Link href="/guide" onClick={onLeave} className="inline-flex min-h-11 items-center font-medium text-accent-text hover:underline sm:min-h-0">
          Read the user guide
        </Link>
      </p>
    </div>
  );
}

/** The first screen of a new person, on every page that needs an account. */
export function NoAccountYet() {
  const roles = useMe().data?.membership.roles ?? [];
  const guided = canCreateAccounts(roles);
  // Anybody else needs a second person, for the strategy or for the limits.
  const alone = roles.includes("RETAIL_TRADER") && canSetLimits(roles);
  return (
    <Empty
      title={alone ? "Let the platform set everything up" : guided ? "Let the platform test strategies for you" : "You have no account yet"}
      action={
        <span className="flex flex-wrap justify-center gap-2">
          {guided ? (
            <Link href="/start" className={buttonClass("primary")}>
              Start with two questions
            </Link>
          ) : null}
          <Link href="/accounts" className={buttonClass(guided ? "secondary" : "primary")}>
            Create a paper account
          </Link>
        </span>
      }
    >
      {alone
        ? "Say how much simulated money to use and how much of it you can accept to lose. The platform makes the account, tests strategies, sets careful limits and can then run by itself. You confirm once. "
        : guided
        ? "Say how much simulated money to use and how much of it you can accept to lose. The platform makes the account and tests strategies. A second person is needed before a bot can run. "
        : "A paper account trades on a simulated venue with simulated money, so you can try everything without risk. "}
      New here? Read the{" "}
      <Link href="/guide" className="font-medium text-accent-text hover:underline">
        user guide
      </Link>
      .
    </Empty>
  );
}
