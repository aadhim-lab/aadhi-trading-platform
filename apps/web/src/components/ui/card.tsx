import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

/** A titled panel. `aside` sits opposite the title: a badge, a freshness stamp or an action. */
export function Card({
  title,
  aside,
  children,
  className,
  flush = false,
}: {
  title?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  className?: string | undefined;
  /** No padding around the body, for tables and lists that run edge to edge. */
  flush?: boolean;
}) {
  return (
    <section className={cn("rounded-xl border border-line bg-raised", className)}>
      {title ? (
        <header className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-line px-4 py-3">
          <h2 className="text-sm font-semibold">{title}</h2>
          {aside ? <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">{aside}</div> : null}
        </header>
      ) : null}
      <div className={flush ? undefined : "p-4"}>{children}</div>
    </section>
  );
}

/** One headline figure with its label. */
export function Stat({ label, children, hint }: { label: string; children: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium text-fg-muted">{label}</dt>
      <dd className="num mt-1 truncate text-xl font-semibold tracking-tight">{children}</dd>
      {hint ? <dd className="mt-0.5 text-xs text-fg-muted">{hint}</dd> : null}
    </div>
  );
}
