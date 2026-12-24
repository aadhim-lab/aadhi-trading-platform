import type { Metadata } from "next";
import { EligibilityScreen } from "@/features/eligibility";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.eligibility };

export default function Page() {
  return <EligibilityScreen />;
}
