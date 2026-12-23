import type { Metadata } from "next";
import { ReportsScreen } from "@/features/reports";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.reports };

export default function Page() {
  return <ReportsScreen />;
}
