import type { Metadata } from "next";
import { RiskScreen } from "@/features/risk";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.risk };

export default function Page() {
  return <RiskScreen />;
}
