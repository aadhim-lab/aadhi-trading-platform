import type { Metadata } from "next";
import { cookies } from "next/headers";
import { SettingsScreen } from "@/features/settings";
import { copy } from "@/lib/copy";
import { THEME_COOKIE, parseTheme } from "@/lib/theme";

export const metadata: Metadata = { title: copy.settings };

export default async function Page() {
  return <SettingsScreen theme={parseTheme((await cookies()).get(THEME_COOKIE)?.value)} />;
}
