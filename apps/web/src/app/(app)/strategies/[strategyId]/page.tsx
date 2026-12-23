import type { Metadata } from "next";
import { StrategyScreen } from "@/features/strategies";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.strategies };

export default async function Page({ params }: { params: Promise<{ strategyId: string }> }) {
  const { strategyId } = await params;
  return <StrategyScreen strategyId={strategyId} />;
}
