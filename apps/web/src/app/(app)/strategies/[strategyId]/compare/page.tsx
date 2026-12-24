import type { Metadata } from "next";
import { VersionComparisonScreen } from "@/features/version-comparison";

export const metadata: Metadata = { title: "Compare versions" };

export default async function Page({ params }: { params: Promise<{ strategyId: string }> }) {
  const { strategyId } = await params;
  return <VersionComparisonScreen strategyId={strategyId} />;
}
