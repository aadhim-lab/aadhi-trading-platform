import type { Metadata } from "next";
import { OpportunitiesScreen } from "@/features/opportunities";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.opportunities };

export default function Page() {
  return <OpportunitiesScreen />;
}
