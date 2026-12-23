"use client";

import { CircleAlert, Inbox } from "lucide-react";
import type { ReactNode } from "react";
import { isProblem } from "@/lib/api";
import { problemText, reasonText } from "@/lib/copy";
import { cn } from "@/lib/cn";
import { Button } from "./button";

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden="true" className={cn("animate-pulse rounded-md bg-muted", className)} />;
}

/** Placeholder rows while a panel loads. Screen readers hear "Loading" once. */
export function Loading({ rows = 3, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div role="status" className="space-y-2 p-4">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, index) => (
        <Skeleton key={index} className="h-5 w-full" />
      ))}
    </div>
  );
}

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 px-4 py-8 text-center">
      <Inbox aria-hidden="true" className="size-6 text-fg-muted" />
      <p className="text-sm font-medium">{title}</p>
      {children ? <p className="max-w-prose text-sm text-fg-muted">{children}</p> : null}
      {action}
    </div>
  );
}

/**
 * What went wrong, in words, with the reference support needs and a way to try again.
 * Never shows a figure from before the failure as if it were current.
 */
export function Failure({ error, onRetry, what }: { error: unknown; onRetry?: () => void; what: string }) {
  const problem = isProblem(error) ? error : null;
  // Nothing answers at this address: the service behind this panel is not running yet.
  const text = !problem
    ? "The connection was lost."
    : problem.code === "NOT_FOUND"
      ? "This part of the platform is not available yet."
      : problemText(problem.code, problem.problem.detail);
  const reference = problem?.problem.request_id ?? problem?.problem.trace_id;
  return (
    <div role="alert" className="flex flex-col items-start gap-2 p-4">
      <p className="flex items-center gap-2 text-sm font-medium text-negative">
        <CircleAlert aria-hidden="true" className="size-4 shrink-0" />
        Could not load {what}
      </p>
      <p className="text-sm text-fg-muted">{text}</p>
      {reference ? <p className="num text-xs text-fg-muted">Reference {reference}</p> : null}
      {onRetry ? (
        <Button size="sm" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  );
}

/** An inline message under a form after a change was refused. `labels` names fields as the form does. */
export function FormError({ error, labels }: { error: unknown; labels?: Readonly<Record<string, string>> }) {
  if (!error) return null;
  const problem = isProblem(error) ? error : null;
  const fields = problem?.problem.errors ?? [];
  return (
    <div role="alert" className="rounded-lg bg-negative-soft px-3 py-2 text-sm text-negative">
      <p className="font-medium">
        {problem ? problemText(problem.code, problem.problem.detail) : "The connection was lost. Nothing was changed twice; try again."}
      </p>
      {fields.length > 0 ? (
        <ul className="mt-1 list-disc pl-5">
          {fields.map((field) => (
            <li key={`${field.field}:${field.message}`}>
              {labels?.[field.field] ?? field.field}: {field.message}
            </li>
          ))}
        </ul>
      ) : null}
      {problem?.problem.reason_codes?.length ? (
        <p className="mt-1 text-xs">Reason: {problem.problem.reason_codes.map(reasonText).join(", ")}</p>
      ) : null}
    </div>
  );
}
