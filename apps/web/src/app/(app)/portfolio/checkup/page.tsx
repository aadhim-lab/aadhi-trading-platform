import type { Metadata } from "next";
import { CheckupScreen } from "@/features/checkup";

export const metadata: Metadata = { title: "Trade check-up" };

export default function Page() {
  return <CheckupScreen />;
}
