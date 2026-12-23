import type { Schemas } from "@aadhi/contracts";
import { ArrowLeftRight, Bot, CandlestickChart, ChartPie, FileText, FlaskConical, House, MessageCircleQuestionMark, ReceiptText, ScrollText, Settings, ShieldAlert, Users, Wallet, type LucideIcon } from "lucide-react";
import type { Route } from "next";
import { copy } from "@/lib/copy";

type Role = Schemas["Role"];

export interface NavItem {
  href: Route;
  label: string;
  icon: LucideIcon;
  /** Shown only to these roles. The server enforces access; this only hides what would be refused. */
  roles?: readonly Role[];
}

/**
 * One list drives the side bar on a desktop and the tab bar on a phone. A section is added
 * here when its screen works against the real service, not before.
 */
export const NAV: readonly NavItem[] = [
  { href: "/", label: copy.home, icon: House },
  { href: "/markets", label: copy.markets, icon: CandlestickChart },
  { href: "/trade", label: copy.trade, icon: ArrowLeftRight },
  { href: "/portfolio", label: copy.portfolio, icon: ChartPie },
  {
    href: "/strategies",
    label: copy.strategies,
    icon: FlaskConical,
    roles: [
      "RESEARCHER",
      "RETAIL_TRADER",
      "PORTFOLIO_MANAGER",
      "TRADER_OPERATOR",
      "TENANT_ADMIN",
      "STRATEGY_PUBLISHER",
      "RISK_OFFICER",
      "COMPLIANCE_OFFICER",
    ],
  },
  { href: "/bots", label: copy.bots, icon: Bot },
  { href: "/accounts", label: copy.accounts, icon: Wallet },
  { href: "/costs", label: copy.costs, icon: ReceiptText },
  { href: "/reports", label: copy.reports, icon: FileText },
  { href: "/assistant", label: copy.assistant, icon: MessageCircleQuestionMark },
  { href: "/risk", label: copy.risk, icon: ShieldAlert },
  { href: "/people", label: copy.people, icon: Users, roles: ["TENANT_ADMIN"] },
  {
    href: "/audit",
    label: copy.audit,
    icon: ScrollText,
    roles: ["TENANT_ADMIN", "COMPLIANCE_OFFICER", "RISK_OFFICER", "PLATFORM_SUPPORT"],
  },
  { href: "/settings", label: copy.settings, icon: Settings },
];

export function visibleNav(roles: readonly Role[] | undefined): readonly NavItem[] {
  return NAV.filter((item) => !item.roles || item.roles.some((role) => roles?.includes(role)));
}

/** A phone's tab bar holds this many sections; the rest sit behind "More". */
export const PHONE_TABS = 4;

export function isCurrent(href: string, pathname: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}
