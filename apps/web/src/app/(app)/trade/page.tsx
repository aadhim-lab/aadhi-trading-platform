import type { Metadata } from "next";
import { TradeScreen } from "@/features/trade";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.trade };

export default async function Page({ searchParams }: { searchParams: Promise<{ instrument?: string | string[] }> }) {
  const { instrument } = await searchParams;
  const chosen = typeof instrument === "string" && /^ins_[0-9a-z]{26}$/.test(instrument) ? instrument : null;
  return <TradeScreen instrumentId={chosen} />;
}
