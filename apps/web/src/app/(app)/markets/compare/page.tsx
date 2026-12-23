import type { Metadata } from "next";
import { CompareScreen } from "@/features/compare";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.compare };

export default async function Page({ searchParams }: { searchParams: Promise<{ ids?: string | string[] }> }) {
  const { ids } = await searchParams;
  const wanted = typeof ids === "string" ? ids.split(",").filter((id) => /^ins_[0-9a-z]{26}$/.test(id)) : [];
  return <CompareScreen initial={[...new Set(wanted)]} />;
}
