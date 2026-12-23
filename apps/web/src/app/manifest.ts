import type { MetadataRoute } from "next";
import { brand } from "@/lib/brand";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: brand.productName,
    short_name: brand.shortName,
    description: brand.legalNotice,
    start_url: "/",
    display: "standalone",
    icons: [
      { src: brand.assets.icon_192, sizes: "192x192", type: "image/png" },
      { src: brand.assets.icon_512, sizes: "512x512", type: "image/png" },
    ],
  };
}
