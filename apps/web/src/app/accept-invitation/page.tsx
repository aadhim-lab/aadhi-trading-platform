import type { Metadata } from "next";
import { PublicFrame } from "@/components/shell/public-frame";
import { AcceptInvitationScreen } from "@/features/accept-invitation";

export const metadata: Metadata = { title: "Accept your invitation", referrer: "no-referrer" };

export default async function Page({ searchParams }: { searchParams: Promise<{ token?: string | string[] }> }) {
  const { token } = await searchParams;
  return (
    <PublicFrame title="Accept your invitation">
      <AcceptInvitationScreen token={typeof token === "string" ? token : undefined} />
    </PublicFrame>
  );
}
