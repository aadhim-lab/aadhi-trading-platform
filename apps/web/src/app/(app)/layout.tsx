import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { AppShell } from "@/components/shell/app-shell";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "@/lib/server/session";

export default async function SignedInLayout({ children }: { children: ReactNode }) {
  const jar = await cookies();
  // No session cookie at all: go to sign-in without drawing anything. Whether a cookie is
  // still good is decided by the API on the first call, never by the page.
  if (!jar.has(ACCESS_COOKIE) && !jar.has(REFRESH_COOKIE)) redirect("/sign-in");
  return <AppShell>{children}</AppShell>;
}
