import type { ReactNode } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { brand } from "@/lib/brand";
import { Logo } from "./logo";

/** The frame for screens outside a session: sign-in and accepting an invitation. */
export function PublicFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-md flex-col justify-center px-4 py-10">
      <Logo className="mb-8 h-10 w-auto self-start" />
      <section className="rounded-2xl border border-line bg-raised p-6 shadow-pop">
        <h1 className="mb-5 text-xl font-semibold tracking-tight">{title}</h1>
        {children}
      </section>
      <p className="mt-6 flex items-start gap-2 text-xs leading-relaxed text-fg-muted">
        <SimulatedBadge className="mt-0.5 shrink-0" />
        <span>{brand.legalNotice}</span>
      </p>
    </main>
  );
}
