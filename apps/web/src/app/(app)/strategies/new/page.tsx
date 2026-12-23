import type { Metadata } from "next";
import { NewStrategyScreen } from "@/features/strategy-builder";

export const metadata: Metadata = { title: "New strategy" };

export default function Page() {
  return <NewStrategyScreen />;
}
