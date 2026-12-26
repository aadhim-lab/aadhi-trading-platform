import type { Metadata } from "next";
import { UserGuideScreen } from "@/features/user-guide";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.userGuide };

export default function Page() {
  return <UserGuideScreen />;
}
