import type { Metadata } from "next";
import { AssistantScreen } from "@/features/assistant";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.assistant };

export default async function Page({ searchParams }: { searchParams: Promise<{ decision?: string | string[] }> }) {
  const { decision } = await searchParams;
  return <AssistantScreen decisionId={typeof decision === "string" && /^dec_[0-9a-z]{26}$/.test(decision) ? decision : null} />;
}
