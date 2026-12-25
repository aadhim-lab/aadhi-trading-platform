import { Lock } from "lucide-react";
import { cn } from "@/lib/cn";

/**
 * The line a price provider's terms require beside its figures and anything worked out from
 * them. The words come from the service, so that they are the same in a report file, on the
 * web and on a phone. Nothing is shown when no figure here is restricted.
 */
export function SharingNotice({ text, className }: { text: string | null | undefined; className?: string }) {
  if (!text) return null;
  return (
    <span role="note" className={cn("flex items-start gap-1.5 text-xs font-medium text-warning", className)}>
      <Lock aria-hidden="true" className="mt-0.5 size-3 shrink-0" />
      {text}
    </span>
  );
}
