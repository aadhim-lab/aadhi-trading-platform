import type { Metadata } from "next";
import { PublicFrame } from "@/components/shell/public-frame";
import { CheckRecordScreen } from "@/features/check-record";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.checkRecord };

export default function Page() {
  return (
    <PublicFrame title={copy.checkRecord}>
      <CheckRecordScreen />
    </PublicFrame>
  );
}
