import type { Metadata } from "next";
import { CostsScreen } from "@/features/costs";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.costs };

export default function Page() {
  return <CostsScreen />;
}
