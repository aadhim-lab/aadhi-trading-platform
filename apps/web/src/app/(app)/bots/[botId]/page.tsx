import type { Metadata } from "next";
import { BotScreen } from "@/features/bots";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.bots };

export default async function Page({ params }: { params: Promise<{ botId: string }> }) {
  const { botId } = await params;
  return <BotScreen botId={botId} />;
}
