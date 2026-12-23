import type { Metadata } from "next";
import { InstrumentScreen } from "@/features/markets";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.markets };

export default async function Page({ params }: { params: Promise<{ instrumentId: string }> }) {
  const { instrumentId } = await params;
  return <InstrumentScreen instrumentId={instrumentId} />;
}
