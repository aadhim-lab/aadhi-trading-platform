import type { Metadata } from "next";
import { BotsScreen } from "@/features/bots";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.bots };

export default function Page() {
  return <BotsScreen />;
}
