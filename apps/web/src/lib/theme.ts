export type Theme = "system" | "light" | "dark";
export const THEME_COOKIE = "aq_theme";

export function parseTheme(value: string | undefined): Theme {
  return value === "light" || value === "dark" ? value : "system";
}
