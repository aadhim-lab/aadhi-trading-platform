import type { Metadata } from "next";
import { PortfolioScreen } from "@/features/portfolio";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.portfolio };

export default function Page() {
  return <PortfolioScreen />;
}
