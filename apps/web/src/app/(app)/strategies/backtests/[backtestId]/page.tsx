import type { Metadata } from "next";
import { BacktestScreen } from "@/features/backtest";

export const metadata: Metadata = { title: "Backtest" };

export default async function Page({ params }: { params: Promise<{ backtestId: string }> }) {
  const { backtestId } = await params;
  return <BacktestScreen backtestId={backtestId} />;
}
