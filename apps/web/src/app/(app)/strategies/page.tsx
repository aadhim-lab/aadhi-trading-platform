import type { Metadata } from "next";
import { StrategiesScreen } from "@/features/strategies";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.strategies };

export default function Page() {
  return <StrategiesScreen />;
}
