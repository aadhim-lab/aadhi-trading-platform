import type { Metadata } from "next";
import { OpportunityScreen } from "@/features/opportunities";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.opportunities };

export default async function Page({ params }: { params: Promise<{ candidateId: string }> }) {
  const { candidateId } = await params;
  return <OpportunityScreen candidateId={candidateId} />;
}
