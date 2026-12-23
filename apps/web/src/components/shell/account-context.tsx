"use client";

import type { Schemas } from "@aadhi/contracts";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { useAccounts } from "@/lib/queries";

type Account = Schemas["Account"];
const STORAGE_KEY = "aq_account";

interface AccountState {
  accounts: readonly Account[] | undefined;
  /** The account every screen is showing, or null when there is none yet. */
  account: Account | null;
  select: (accountId: string) => void;
  isLoading: boolean;
  error: unknown;
  retry: () => void;
}

const AccountContext = createContext<AccountState | null>(null);

function remembered(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

export function AccountProvider({ children }: { children: ReactNode }) {
  const query = useAccounts();
  const [chosen, setChosen] = useState<string | null>(() => (typeof window === "undefined" ? null : remembered()));

  const select = useCallback((accountId: string) => {
    setChosen(accountId);
    try {
      window.localStorage.setItem(STORAGE_KEY, accountId);
    } catch {
      // Private browsing: the choice lasts for this visit only.
    }
  }, []);

  const value = useMemo<AccountState>(() => {
    const accounts = query.data;
    const usable = accounts?.filter((account) => account.status !== "CLOSED") ?? [];
    const account = usable.find((item) => item.account_id === chosen) ?? usable[0] ?? null;
    return {
      accounts,
      account,
      select,
      isLoading: query.isPending,
      error: query.error,
      retry: () => void query.refetch(),
    };
  }, [query, chosen, select]);

  return <AccountContext.Provider value={value}>{children}</AccountContext.Provider>;
}

export function useAccount(): AccountState {
  const state = useContext(AccountContext);
  if (!state) throw new Error("useAccount needs an AccountProvider above it");
  return state;
}
