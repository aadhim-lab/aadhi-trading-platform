/* eslint-disable @next/next/no-img-element -- the logo is a small local SVG; nothing to optimise */
import { brand } from "@/lib/brand";
import { cn } from "@/lib/cn";

/** The logo for the active colour scheme. The two files differ only in their ink colour. */
export function Logo({ variant = "full", className }: { variant?: "full" | "mark"; className?: string }) {
  const [light, dark] =
    variant === "full"
      ? [brand.assets.logo_light, brand.assets.logo_dark]
      : [brand.assets.mark_light, brand.assets.mark_dark];
  const size = variant === "full" ? { width: 241, height: 64 } : { width: 64, height: 64 };
  return (
    <>
      <img src={light} alt={brand.productName} {...size} className={cn("logo-light", className)} />
      <img src={dark} alt={brand.productName} {...size} className={cn("logo-dark", className)} />
    </>
  );
}
