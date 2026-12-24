import type { Metadata } from "next";
import { RebalanceScreen } from "@/features/rebalance";

export const metadata: Metadata = { title: "Rebalance" };

export default function Page() {
  return <RebalanceScreen />;
}
