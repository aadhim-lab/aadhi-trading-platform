import type { Metadata } from "next";
import { AccountsScreen } from "@/features/accounts";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.accounts };

export default function Page() {
  return <AccountsScreen />;
}
