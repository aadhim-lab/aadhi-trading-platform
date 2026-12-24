import type { Metadata, Viewport } from "next";
import { cookies } from "next/headers";
import type { ReactNode } from "react";
import { brand } from "@/lib/brand";
import { THEME_COOKIE, parseTheme } from "@/lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: brand.productName, template: `%s · ${brand.productName}` },
  description: brand.legalNotice,
  applicationName: brand.productName,
  icons: { icon: brand.assets.favicon, apple: brand.assets.apple_touch_icon },
  robots: { index: false, follow: false },
};

// "cover" lets the page reach the edges of the screen and tells it how far to keep clear of them.
// Without it, a page opened from an iPhone's home screen runs behind the home line and is not told
// (https://bugs.webkit.org/show_bug.cgi?id=236445). globals.css and the bottom bar use the distances.
export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default async function RootLayout({ children }: { children: ReactNode }) {
  // The theme is read on the server, so the page never flashes the wrong colours.
  const theme = parseTheme((await cookies()).get(THEME_COOKIE)?.value);
  return (
    <html lang="en" {...(theme === "system" ? {} : { "data-theme": theme })}>
      <body className="antialiased">{children}</body>
    </html>
  );
}
