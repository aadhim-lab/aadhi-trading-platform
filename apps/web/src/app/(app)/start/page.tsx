import type { Metadata } from "next";
import { GuidedStartScreen } from "@/features/guided-start";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.guidedStart };

export default async function Page({ searchParams }: { searchParams: Promise<{ plan?: string | string[] }> }) {
  const { plan } = await searchParams;
  return <GuidedStartScreen planId={typeof plan === "string" && plan !== "" ? plan : null} />;
}
