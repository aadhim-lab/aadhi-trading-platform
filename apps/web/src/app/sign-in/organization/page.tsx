import type { Metadata } from "next";
import { PublicFrame } from "@/components/shell/public-frame";
import { SignInScreen } from "@/features/sign-in";
import { copy } from "@/lib/copy";

export const metadata: Metadata = { title: copy.signIn };

type Query = Record<string, string | string[] | undefined>;

/** Where an organization's identity provider sends a person back to. */
export default async function Page({ searchParams }: { searchParams: Promise<Query> }) {
  const query = await searchParams;
  const text = (name: string) => (typeof query[name] === "string" ? query[name] : "");
  return (
    <PublicFrame title={copy.signIn}>
      <SignInScreen returned={{ code: text("code"), state: text("state") }} />
    </PublicFrame>
  );
}
