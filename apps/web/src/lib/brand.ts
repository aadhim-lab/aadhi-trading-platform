import brandFile from "../../../../packages/brand/brand.json";

/** Name, domain, logo paths and standing notices. The only source is packages/brand. */
export const brand = {
  companyName: brandFile.company_name,
  productName: brandFile.product_name,
  shortName: brandFile.short_name,
  domain: brandFile.domain,
  legalNotice: brandFile.legal_notice,
  simulatedLabel: brandFile.simulated_label,
  /** Paths under /brand, copied there by scripts/brand.mjs. */
  assets: Object.fromEntries(
    Object.entries(brandFile.logos).map(([name, path]) => [name, `/brand/${path.replace(/^assets\//, "")}`]),
  ) as Record<keyof typeof brandFile.logos, string>,
} as const;
