import type { Metadata } from "next";
import { WatchScreen } from "@/features/watch";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.watchlists };

export default function Page() {
  return <WatchScreen />;
}
