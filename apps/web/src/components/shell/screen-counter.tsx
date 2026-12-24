"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { useApi } from "@/lib/api";
import { useProductAnalytics } from "@/lib/queries";
import { screenOf } from "@/lib/screens";

/** Counts the screens a person opens, only while they allow it. It shows nothing, also when it fails. */
export function ScreenCounter() {
  const api = useApi();
  const pathname = usePathname();
  const allowed = useProductAnalytics().data?.allowed;
  const handled = useRef<string | null>(null);
  useEffect(() => {
    if (allowed === undefined || handled.current === pathname) return;
    // A screen opened before the person said yes is not counted afterwards.
    handled.current = pathname;
    const screen = screenOf(pathname);
    if (!allowed || !screen) return;
    api
      .POST("/v1/product-events", {
        params: { header: { "Idempotency-Key": crypto.randomUUID() } },
        body: { client: "WEB", screens: [screen] },
      })
      .catch(() => undefined);
  }, [api, allowed, pathname]);
  return null;
}
