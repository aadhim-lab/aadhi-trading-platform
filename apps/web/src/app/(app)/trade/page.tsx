import type { Metadata } from "next";
import { TradeScreen } from "@/features/trade";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.trade };

export default async function Page({ searchParams }: { searchParams: Promise<{ instrument?: string | string[]; order?: string | string[] }> }) {
  const { instrument, order } = await searchParams;
  const chosen = typeof instrument === "string" && /^ins_[0-9a-z]{26}$/.test(instrument) ? instrument : null;
  const opened = typeof order === "string" && /^ord_[0-9a-z]{26}$/.test(order) ? order : null;
  return <TradeScreen instrumentId={chosen} orderId={opened} />;
}
