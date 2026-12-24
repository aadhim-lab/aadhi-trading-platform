import type { Metadata } from "next";
import { NewBotScreen } from "@/features/bot-create";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.bots };

export default async function Page({ searchParams }: { searchParams: Promise<{ strategy?: string | string[] }> }) {
  const { strategy } = await searchParams;
  return <NewBotScreen strategyId={typeof strategy === "string" ? strategy : ""} />;
}
