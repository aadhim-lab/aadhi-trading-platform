import type { Metadata } from "next";
import { AuditScreen } from "@/features/audit";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.audit };

export default function Page() {
  return <AuditScreen />;
}
