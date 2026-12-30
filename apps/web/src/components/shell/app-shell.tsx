"use client";

import { Ellipsis, LogOut, OctagonX, WifiOff } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, useSyncExternalStore, type ReactNode } from "react";
import { SimulatedBadge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { AlertBell } from "@/features/alerts";
import { EmergencyStopButton } from "@/features/emergency-stop";
import { HelpButton } from "@/features/next-steps";
import { ApiProvider } from "@/lib/api";
import { brand } from "@/lib/brand";
import { cn } from "@/lib/cn";
import { HALT_SCOPE, copy } from "@/lib/copy";
import { leaveOnce } from "@/lib/leave";
import { useHalts, useMe } from "@/lib/queries";
import { AccountProvider, useAccount } from "./account-context";
import { LiveUpdates } from "./live-updates";
import { Logo } from "./logo";
import { PHONE_TABS, isCurrent, visibleNav } from "./nav";
import { ScreenCounter } from "./screen-counter";

const toSignIn = leaveOnce(() => {
  // A full page load on purpose: it drops everything this page held in memory.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign("/sign-in");
});

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <ApiProvider onSignedOut={toSignIn}>
      <AccountProvider>
        <LiveUpdates />
        <ScreenCounter />
        <Frame>{children}</Frame>
      </AccountProvider>
    </ApiProvider>
  );
}

/** The layout every signed-in screen shares. Tests render it with their own providers. */
export function Frame({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const me = useMe();
  const items = visibleNav(me.data?.membership.roles);
  // A phone shows the first sections as tabs. When more exist, the rest open from "More".
  const tabs = items.length > PHONE_TABS + 1 ? items.slice(0, PHONE_TABS) : items;
  const rest = items.slice(tabs.length);
  const [moreOpen, setMoreOpen] = useState(false);
  const tabClass = "flex min-h-14 min-w-0 flex-1 flex-col items-center justify-center gap-0.5 px-1 text-[0.6875rem] font-medium";

  return (
    <div className="flex min-h-dvh flex-col lg:flex-row">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded-lg focus:bg-raised focus:px-4 focus:py-2 focus:shadow-pop"
      >
        Skip to content
      </a>

      <aside className="hidden w-60 shrink-0 flex-col border-r border-line bg-subtle lg:flex">
        <Link href="/" className="flex h-16 items-center px-5">
          <Logo className="h-8 w-auto" />
        </Link>
        <nav aria-label="Main" className="flex-1 space-y-1 px-3 py-2">
          {items.map(({ href, label, icon: Icon }) => {
            const current = isCurrent(href, pathname);
            return (
              <Link
                key={href}
                href={href}
                aria-current={current ? "page" : undefined}
                className={cn(
                  "flex min-h-10 items-center gap-3 rounded-lg px-3 text-sm font-medium",
                  current ? "bg-accent-soft text-accent-text" : "text-fg-muted hover:bg-muted hover:text-fg",
                )}
              >
                <Icon aria-hidden="true" className="size-4.5" />
                {label}
              </Link>
            );
          })}
        </nav>
        <p className="border-t border-line px-5 py-4 text-xs leading-relaxed text-fg-muted">{brand.legalNotice}</p>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <SimulationBar />
        <header className="sticky top-[env(safe-area-inset-top)] z-20 flex h-14 items-center gap-3 border-b border-line bg-bg/95 px-4 backdrop-blur lg:h-16 lg:px-6">
          <Link href="/" className="lg:hidden" aria-label={copy.home}>
            <Logo variant="mark" className="size-8" />
          </Link>
          <AccountSwitcher />
          <div className="ml-auto flex shrink-0 items-center gap-2">
            <EmergencyStopButton compact />
            <HelpButton />
            <AlertBell />
            <UserMenu />
          </div>
        </header>
        <OfflineBanner />
        <HaltBanner />
        <main id="main" tabIndex={-1} className="flex-1 px-4 pt-5 pb-[calc(6rem+env(safe-area-inset-bottom))] outline-none lg:px-6 lg:pb-10">
          <div className="mx-auto w-full max-w-6xl">{children}</div>
        </main>
      </div>

      <nav
        aria-label="Main"
        className="fixed inset-x-0 bottom-0 z-20 flex border-t border-line bg-bg/95 pr-[env(safe-area-inset-right)] pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] backdrop-blur lg:hidden"
      >
        {tabs.map(({ href, label, icon: Icon }) => {
          const current = isCurrent(href, pathname);
          return (
            <Link
              key={href}
              href={href}
              aria-current={current ? "page" : undefined}
              className={cn(tabClass, current ? "text-accent-text" : "text-fg-muted")}
            >
              <Icon aria-hidden="true" className="size-5" />
              <span className="max-w-full truncate">{label}</span>
            </Link>
          );
        })}
        {rest.length > 0 ? (
          <button
            type="button"
            aria-haspopup="dialog"
            onClick={() => setMoreOpen(true)}
            className={cn(tabClass, rest.some((item) => isCurrent(item.href, pathname)) ? "text-accent-text" : "text-fg-muted")}
          >
            <Ellipsis aria-hidden="true" className="size-5" />
            <span className="max-w-full truncate">{copy.more}</span>
          </button>
        ) : null}
      </nav>
      <Dialog open={moreOpen} onClose={() => setMoreOpen(false)} title={copy.more}>
        <ul className="-mx-2">
          {rest.map(({ href, label, icon: Icon }) => {
            const current = isCurrent(href, pathname);
            return (
              <li key={href}>
                <Link
                  href={href}
                  aria-current={current ? "page" : undefined}
                  onClick={() => setMoreOpen(false)}
                  className={cn(
                    "flex min-h-12 items-center gap-3 rounded-lg px-3 text-sm font-medium",
                    current ? "bg-accent-soft text-accent-text" : "hover:bg-muted",
                  )}
                >
                  <Icon aria-hidden="true" className="size-5" />
                  {label}
                </Link>
              </li>
            );
          })}
        </ul>
      </Dialog>
    </div>
  );
}

/** On every signed-in screen: what you see is simulated (execution plan rule 7). */
function SimulationBar() {
  return (
    <div className="flex flex-wrap items-center justify-center gap-x-2 gap-y-0.5 bg-simulated-soft px-4 py-1.5 text-xs font-medium text-simulated">
      <SimulatedBadge className="bg-transparent px-0 font-bold uppercase tracking-wide" />
      <span>
        {copy.paperOnly}. {copy.liveOff}.
      </span>
    </div>
  );
}

function AccountSwitcher() {
  const { accounts, account, select, isLoading, error } = useAccount();
  if (isLoading) return <span className="text-sm text-fg-muted">Loading accounts…</span>;
  if (error) return <span className="text-sm text-negative">Accounts unavailable</span>;
  const open = accounts?.filter((item) => item.status !== "CLOSED") ?? [];
  if (open.length === 0 || !account) {
    return (
      <Link href="/accounts" className="hidden sm:inline text-sm font-medium text-accent-text underline underline-offset-4">
        Create a paper account
      </Link>
    );
  }
  return (
    <label className="flex min-w-0 items-center gap-2 text-sm">
      <span className="sr-only sm:not-sr-only sm:text-fg-muted">Account</span>
      <select
        value={account.account_id}
        onChange={(event) => select(event.target.value)}
        className="min-h-11 w-full min-w-0 max-w-[11rem] truncate rounded-lg border border-line-strong bg-raised px-2 text-base font-medium sm:min-h-9 sm:max-w-xs sm:text-sm"
      >
        {open.map((item) => (
          <option key={item.account_id} value={item.account_id}>
            {item.name}
          </option>
        ))}
      </select>
    </label>
  );
}

function onConnectionChange(changed: () => void): () => void {
  window.addEventListener("online", changed);
  window.addEventListener("offline", changed);
  return () => {
    window.removeEventListener("online", changed);
    window.removeEventListener("offline", changed);
  };
}

/** Shown while the browser has no connection. Orders are never queued to be sent later. */
function OfflineBanner() {
  const online = useSyncExternalStore(
    onConnectionChange,
    () => navigator.onLine,
    () => true,
  );
  return (
    <div role="status">
      {online ? null : (
        <p className="flex items-center gap-3 bg-warning-soft px-4 py-2 text-sm font-medium text-warning lg:px-6">
          <WifiOff aria-hidden="true" className="size-4 shrink-0" />
          You are offline. What you see may be out of date, and nothing you send now will arrive later.
        </p>
      )}
    </div>
  );
}

function HaltBanner() {
  const halts = useHalts();
  const active = halts.data?.filter((halt) => halt.status === "ACTIVE") ?? [];
  if (active.length === 0) return null;
  const first = active[0]!;
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 bg-negative-soft px-4 py-2 text-sm text-negative lg:px-6">
      <OctagonX aria-hidden="true" className="size-4 shrink-0" />
      <p className="font-semibold">
        Trading is stopped: {HALT_SCOPE[first.scope].toLowerCase()}
        {active.length > 1 ? ` and ${active.length - 1} more` : ""}
      </p>
      <Link href="/risk" className="font-medium underline underline-offset-4">
        Review on the Risk screen
      </Link>
    </div>
  );
}

function UserMenu() {
  const me = useMe();
  const [leaving, setLeaving] = useState(false);

  async function signOut() {
    setLeaving(true);
    try {
      await fetch("/session/sign-out", { method: "POST" });
    } finally {
      toSignIn();
    }
  }

  return (
    <div className="flex items-center gap-2">
      {me.data ? (
        <Link href="/settings" className="hidden max-w-40 truncate text-sm font-medium hover:underline md:block">
          {me.data.user.display_name}
        </Link>
      ) : null}
      <Button
        variant="ghost"
        size="sm"
        busy={leaving}
        onClick={() => void signOut()}
        icon={<LogOut aria-hidden="true" className="size-4" />}
        aria-label={copy.signOut}
      >
        <span className="hidden xl:inline">{copy.signOut}</span>
      </Button>
    </div>
  );
}
