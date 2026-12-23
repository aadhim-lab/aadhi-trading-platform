import type { Metadata } from "next";
import { ImportScreen } from "@/features/import";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.importTrades };

export default function Page() {
  return <ImportScreen />;
}
