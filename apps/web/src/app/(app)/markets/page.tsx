import type { Metadata } from "next";
import { MarketsScreen } from "@/features/markets";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.markets };

export default function Page() {
  return <MarketsScreen />;
}
