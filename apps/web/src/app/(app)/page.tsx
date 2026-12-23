import type { Metadata } from "next";
import { HomeScreen } from "@/features/home";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.home };

export default function Page() {
  return <HomeScreen />;
}
