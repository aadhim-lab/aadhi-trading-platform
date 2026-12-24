import type { Metadata } from "next";
import { StatementsScreen } from "@/features/statements";

export const metadata: Metadata = { title: "Statements" };

export default function Page() {
  return <StatementsScreen />;
}
