import type { Metadata } from "next";
import { DecisionScreen } from "@/features/decision";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.decision };

export default async function Page({ params }: { params: Promise<{ decisionId: string }> }) {
  const { decisionId } = await params;
  return <DecisionScreen decisionId={decisionId} />;
}
