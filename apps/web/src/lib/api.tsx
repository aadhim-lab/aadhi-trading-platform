"use client";

import { ApiProblemError, createApiClient, newIdempotencyKey, type ApiClient } from "@aadhi/contracts";
import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";

const ApiContext = createContext<ApiClient | null>(null);

/** The typed API client. Every call goes to /api on this origin; the server adds the token. */
export function useApi(): ApiClient {
  const client = useContext(ApiContext);
  if (!client) throw new Error("useApi needs an ApiProvider above it");
  return client;
}

export function isProblem(error: unknown, code?: ApiProblemError["code"]): error is ApiProblemError {
  return error instanceof ApiProblemError && (code === undefined || error.code === code);
}

/** Server errors and lost connections are worth another try; a refusal is not. */
function shouldRetry(failures: number, error: unknown): boolean {
  if (failures >= 2) return false;
  return !(error instanceof ApiProblemError) || error.status >= 500;
}

export function makeQueryClient(onSignedOut?: () => void): QueryClient {
  return new QueryClient({
    queryCache: new QueryCache({
      onError(error) {
        if (isProblem(error, "UNAUTHENTICATED")) onSignedOut?.();
      },
    }),
    defaultOptions: {
      queries: { staleTime: 5_000, retry: shouldRetry, refetchOnWindowFocus: true },
      // A change is never repeated automatically. The person repeats it, with the same key.
      // Without a connection it fails at once: left to its default, the library would keep it
      // and send it by itself when the connection returns, and no order may wait like that.
      mutations: { retry: false, networkMode: "always" },
    },
  });
}

export interface ApiProviderProps {
  children: ReactNode;
  /** Tests pass their own client and query client. */
  client?: ApiClient;
  queryClient?: QueryClient;
  onSignedOut?: () => void;
}

export function ApiProvider({ children, client, queryClient, onSignedOut }: ApiProviderProps) {
  const [api] = useState(() => client ?? createApiClient({ baseUrl: "/api" }));
  const [queries] = useState(() => queryClient ?? makeQueryClient(onSignedOut));
  return (
    <ApiContext.Provider value={api}>
      <QueryClientProvider client={queries}>{children}</QueryClientProvider>
    </ApiContext.Provider>
  );
}

/**
 * One idempotency key per intended change. Asking again with the same body returns the same
 * key, so pressing the button twice or retrying after a lost connection can never act twice.
 * A different body is a different change and gets a new key.
 */
export function useIdempotencyKey(): { keyFor: (body: unknown) => string; reset: () => void } {
  const last = useRef<{ body: string; key: string } | null>(null);
  const keyFor = useCallback((body: unknown) => {
    const text = JSON.stringify(body);
    if (last.current?.body !== text) last.current = { body: text, key: newIdempotencyKey() };
    return last.current.key;
  }, []);
  const reset = useCallback(() => {
    last.current = null;
  }, []);
  return { keyFor, reset };
}
