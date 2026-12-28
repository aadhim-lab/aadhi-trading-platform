import type { Metadata } from "next";
import { SignalSourcesScreen } from "@/features/signal-sources";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.signalSources };

export default function Page() {
  return <SignalSourcesScreen />;
}
