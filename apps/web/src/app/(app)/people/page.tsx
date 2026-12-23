import type { Metadata } from "next";
import { PeopleScreen } from "@/features/people";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.people };

export default function Page() {
  return <PeopleScreen />;
}
