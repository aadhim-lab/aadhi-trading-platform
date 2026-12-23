import type { ReactNode } from "react";
import { brand } from "@/lib/brand";
import { cn } from "@/lib/cn";

export type Tone = "neutral" | "positive" | "negative" | "warning" | "accent" | "simulated";

const TONE: Record<Tone, string> = {
  neutral: "bg-muted text-fg",
  positive: "bg-positive-soft text-positive",
  negative: "bg-negative-soft text-negative",
  warning: "bg-warning-soft text-warning",
  accent: "bg-accent-soft text-accent-text",
  simulated: "bg-simulated-soft text-simulated",
};

/** A status label. The words carry the meaning; the colour only supports them. */
export function Badge({
  tone = "neutral",
  icon,
  children,
  className,
  title,
}: {
  tone?: Tone;
  icon?: ReactNode;
  children: ReactNode;
  className?: string | undefined;
  title?: string | undefined;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs font-semibold whitespace-nowrap",
        TONE[tone],
        className,
      )}
    >
      {icon}
      {children}
    </span>
  );
}

/** The mark that every simulated result carries (execution plan rule 7). */
export function SimulatedBadge({ className }: { className?: string }) {
  return (
    <Badge tone="simulated" className={className}>
      {brand.simulatedLabel}
    </Badge>
  );
}
