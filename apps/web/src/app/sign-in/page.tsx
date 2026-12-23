import type { Metadata } from "next";
import { PublicFrame } from "@/components/shell/public-frame";
import { SignInScreen } from "@/features/sign-in";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.signIn };

export default async function Page({ searchParams }: { searchParams: Promise<{ next?: string | string[] }> }) {
  const { next } = await searchParams;
  return (
    <PublicFrame title={copy.signIn}>
      <SignInScreen next={typeof next === "string" ? next : undefined} />
    </PublicFrame>
  );
}
