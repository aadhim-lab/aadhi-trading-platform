import type { Metadata } from "next";
import { AlertsScreen } from "@/features/alerts";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.alerts };

export default function Page() {
  return <AlertsScreen />;
}
