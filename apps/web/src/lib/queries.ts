"use client";

import { ApiProblemError, newIdempotencyKey, unwrap, type ApiClient, type Schemas } from "@aadhi/contracts";
import { keepPreviousData, useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { isProblem, useApi } from "./api";
import { OPEN_ORDER_STATES } from "./copy";
import { ScreenLag } from "./screen-lag";

/** How often live figures are re-read. The live connection (live.ts) makes most changes show sooner. */
const LIVE_MS = 10_000;

export const keys = {
  me: ["me"] as const,
  accounts: ["accounts"] as const,
  portfolio: (accountId: string) => ["portfolio", accountId] as const,
  orders: (accountId: string) => ["orders", accountId] as const,
  bots: (accountId: string) => ["bots", accountId] as const,
  halts: ["halts"] as const,
  riskEvents: (accountId: string) => ["risk-events", accountId] as const,
  audit: (action: string) => ["audit", action] as const,
};

export function useMe() {
  const api = useApi();
  return useQuery({
    queryKey: keys.me,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/me", { signal })),
    staleTime: 60_000,
  });
}

export function useAccounts() {
  const api = useApi();
  return useQuery({
    queryKey: keys.accounts,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/accounts", { params: { query: { limit: 200 } }, signal })).items,
    staleTime: 30_000,
  });
}

export function usePortfolio(accountId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: keys.portfolio(accountId ?? ""),
    enabled: accountId !== null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/portfolio", {
          params: { path: { account_id: accountId! } },
          signal,
        }),
      ),
  });
}

export function useOrders(accountId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: keys.orders(accountId ?? ""),
    enabled: accountId !== null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/orders", { params: { query: { account_id: accountId!, limit: 100 } }, signal }))
        .items,
  });
}

/** Every bot of an account, newest first, across pages: an old bot may still hold something. */
async function allBots(api: ApiClient, accountId: string, signal: AbortSignal | null = null): Promise<Schemas["Bot"][]> {
  const all: Schemas["Bot"][] = [];
  let cursor: string | null | undefined;
  do {
    const query = { account_id: accountId, limit: 200, ...(cursor ? { cursor } : {}) };
    const page: Schemas["BotPage"] = unwrap(await api.GET("/v1/bots", { params: { query }, signal }));
    all.push(...page.items);
    cursor = page.items.length > 0 ? page.next_cursor : null;
  } while (cursor);
  return all;
}

export function useBots(accountId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: keys.bots(accountId ?? ""),
    enabled: accountId !== null,
    refetchInterval: LIVE_MS,
    queryFn: ({ signal }) => allBots(api, accountId!, signal),
  });
}

export function useHalts() {
  const api = useApi();
  return useQuery({
    queryKey: keys.halts,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/risk/halts", { params: { query: { limit: 100 } }, signal })).items,
  });
}

export function useRiskEvents(accountId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: keys.riskEvents(accountId ?? ""),
    enabled: accountId !== null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/risk/events", { params: { query: { account_id: accountId!, limit: 20 } }, signal }),
      ).items,
  });
}

export function useAuditEvents(action: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: keys.audit(action),
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["AuditEventPage"]) => page.next_cursor ?? null,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/audit/events", {
          params: {
            query: { limit: 50, ...(action ? { action } : {}), ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
  });
}

export function useCreateAccount() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["AccountCreate"]; key: string }) =>
      unwrap(await api.POST("/v1/accounts", { params: { header: { "Idempotency-Key": key } }, body })),
    onSuccess: async () => {
      await queries.invalidateQueries({ queryKey: keys.accounts });
      await queries.invalidateQueries({ queryKey: ["next-steps"] });
    },
  });
}

export function useCreateHalt() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["HaltCreate"]; key: string }) =>
      unwrap(await api.POST("/v1/risk/halts", { params: { header: { "Idempotency-Key": key } }, body })),
    // Whatever happened, read the halts again: the screen must show the server's truth.
    onSettled: () => queries.invalidateQueries(),
  });
}

export function useResumeHalt() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ haltId, body, key }: { haltId: string; body: Schemas["HaltResume"]; key: string }) =>
      unwrap(
        await api.POST("/v1/risk/halts/{halt_id}/resume", {
          params: { path: { halt_id: haltId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSettled: () => queries.invalidateQueries(),
  });
}

export function useInstrument(instrumentId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["instrument", instrumentId] as const,
    enabled: instrumentId !== "",
    staleTime: 3_600_000,
    retry: false,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/markets/instruments/{instrument_id}", {
          params: { path: { instrument_id: instrumentId } },
          signal,
        }),
      ),
  });
}

export function useSessions() {
  const api = useApi();
  return useQuery({
    queryKey: ["sessions"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/sessions", { signal })).items,
  });
}

export function useRevokeSession() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ sessionId, key }: { sessionId: string; key: string }) => {
      const result = await api.DELETE("/v1/sessions/{session_id}", {
        params: { path: { session_id: sessionId }, header: { "Idempotency-Key": key } },
      });
      if (result.error !== undefined) unwrap(result);
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["sessions"] }),
  });
}

/** Whether this person lets us count which screens they open, and the notice to show with the question. */
export function useProductAnalytics() {
  const api = useApi();
  return useQuery({
    queryKey: ["product-analytics"] as const,
    staleTime: 300_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/me/product-analytics", { signal })),
  });
}

export function useSetProductAnalytics() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["ProductAnalyticsChoice"]; key: string }) =>
      unwrap(await api.PUT("/v1/me/product-analytics", { params: { header: { "Idempotency-Key": key } }, body })),
    onSuccess: (choice) => queries.setQueryData(["product-analytics"], choice),
    // Refused because the notice changed, or the answer was lost: what stands is asked again.
    onError: () => queries.invalidateQueries({ queryKey: ["product-analytics"] }),
  });
}

/** Which alerts this person gets by email, and whether they confirmed their address. */
export function useEmailAlerts() {
  const api = useApi();
  return useQuery({
    queryKey: ["email-alerts"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/me/email-alerts", { signal })),
  });
}

export function useSetEmailAlerts() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["EmailAlertsChoice"]; key: string }) =>
      unwrap(await api.PUT("/v1/me/email-alerts", { params: { header: { "Idempotency-Key": key } }, body })),
    onSuccess: (choice) => queries.setQueryData(["email-alerts"], choice),
    onError: () => queries.invalidateQueries({ queryKey: ["email-alerts"] }),
  });
}

export function useSendEmailCode() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ key }: { key: string }) =>
      unwrap(await api.POST("/v1/me/email-alerts/code", { params: { header: { "Idempotency-Key": key } } })),
  });
}

export function useConfirmEmail() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ code, key }: { code: string; key: string }) =>
      unwrap(await api.POST("/v1/me/email-alerts/confirm", { params: { header: { "Idempotency-Key": key } }, body: { code } })),
    onSuccess: (choice) => queries.setQueryData(["email-alerts"], choice),
  });
}

export function useAuditIntegrity() {
  const api = useApi();
  // Runs only when asked: it recomputes the whole hash chain on the server.
  return useMutation({
    mutationFn: async () => unwrap(await api.GET("/v1/audit/integrity")),
  });
}

export function useMembers() {
  const api = useApi();
  return useQuery({
    queryKey: ["members"] as const,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/members", { params: { query: { limit: 200 } }, signal })).items,
  });
}

export function useInvitations() {
  const api = useApi();
  return useQuery({
    queryKey: ["invitations"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/invitations", { signal })).items,
  });
}

export function useCreateInvitation() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["InvitationCreate"]; key: string }) =>
      unwrap(await api.POST("/v1/invitations", { params: { header: { "Idempotency-Key": key } }, body })),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["invitations"] }),
  });
}

export function useRevokeInvitation() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ invitationId, key }: { invitationId: string; key: string }) => {
      const result = await api.DELETE("/v1/invitations/{invitation_id}", {
        params: { path: { invitation_id: invitationId }, header: { "Idempotency-Key": key } },
      });
      if (result.error !== undefined) unwrap(result);
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["invitations"] }),
  });
}

export function useReplaceMemberRoles() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, body, key }: { userId: string; body: Schemas["MemberRolesReplace"]; key: string }) =>
      unwrap(
        await api.PUT("/v1/members/{user_id}/roles", {
          params: { path: { user_id: userId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSuccess: () => queries.invalidateQueries({ queryKey: ["members"] }),
  });
}

export function useRemoveMember() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, key }: { userId: string; key: string }) => {
      const result = await api.DELETE("/v1/members/{user_id}", {
        params: { path: { user_id: userId }, header: { "Idempotency-Key": key } },
      });
      if (result.error !== undefined) unwrap(result);
    },
    onSuccess: () => queries.invalidateQueries({ queryKey: ["members"] }),
  });
}

/** Confirm a fresh authenticator code, which the server asks for before a sensitive change. */
export function useStepUp() {
  const api = useApi();
  return useMutation({
    mutationFn: async (code: string) => unwrap(await api.POST("/v1/auth/step-up", { body: { code } })),
  });
}

export interface InstrumentFilter {
  q: string;
  assetClass: Schemas["AssetClass"] | "";
  venue: string;
}

/** The venue whose instruments have prices and take paper orders. */
export const PRICED_VENUE = "SIM";

export function useInstruments(filter: InstrumentFilter) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["instruments", filter] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["InstrumentPage"]) => page.next_cursor ?? null,
    staleTime: 60_000,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/markets/instruments", {
          params: {
            query: {
              limit: 50,
              ...(filter.q ? { q: filter.q } : {}),
              ...(filter.assetClass ? { asset_class: filter.assetClass } : {}),
              ...(filter.venue ? { venue: filter.venue } : {}),
              ...(pageParam ? { cursor: pageParam } : {}),
            },
          },
          signal,
        }),
      ),
  });
}

/** Latest quotes for up to 100 instruments, re-read every few seconds. */
const QUOTES_AT_ONCE = 100;

export function useQuotes(instrumentIds: readonly string[]) {
  const api = useApi();
  const ids = [...instrumentIds].sort();
  const [lag] = useState(() => new ScreenLag());
  const query = useQuery({
    queryKey: ["quotes", ids] as const,
    enabled: ids.length > 0,
    refetchInterval: 5_000,
    queryFn: async ({ signal }) => {
      // The service answers for at most 100 at a time. A row left out would wrongly read "No price".
      const parts = Array.from({ length: Math.ceil(ids.length / QUOTES_AT_ONCE) }, (_, at) => ids.slice(at * QUOTES_AT_ONCE, (at + 1) * QUOTES_AT_ONCE));
      // Not part of the key, or every new number would ask again.
      const measured = lag.sending();
      const answers = await Promise.all(
        parts.map(async (part, at) =>
          unwrap(
            await api.GET("/v1/markets/quotes", {
              params: { query: { instrument_ids: part, ...(at === 0 && measured !== undefined ? { screen_lag_ms: measured } : {}) } },
              // The contract takes one comma-separated value, not a repeated parameter.
              querySerializer: { array: { style: "form", explode: false } },
              signal,
            }),
          ),
        ),
      );
      lag.arrived(answers);
      return answers.flatMap((answer) => answer.items);
    },
  });
  // Changes with every answer, also when the prices in it are the same as before.
  const answeredAt = query.dataUpdatedAt;
  useEffect(() => lag.drawn(), [lag, answeredAt]);
  useEffect(() => () => lag.stop(), [lag]);
  return query;
}

const INTERVAL_SECONDS: Record<Schemas["CandleInterval"], number> = {
  "1m": 60,
  "5m": 300,
  "15m": 900,
  "1h": 3600,
  "1d": 86_400,
};
/** The chart keeps a bounded number of candles, however long the page stays open. */
export const CHART_CANDLES = 120;

/** The futures and options on an instrument for one expiry day, or for the nearest one. */
export function useOptionChain(instrumentId: string, expiry: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["option-chain", instrumentId, expiry] as const,
    refetchInterval: 10_000,
    placeholderData: keepPreviousData,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/markets/instruments/{instrument_id}/option-chain", {
          params: { path: { instrument_id: instrumentId }, query: expiry ? { expiry } : {} },
          signal,
        }),
      ),
  });
}

/** What one bought lot of a future or option comes to at its end, worked out by the server. */
export function useContractPayoff(instrumentId: string, enabled: boolean) {
  const api = useApi();
  return useQuery({
    queryKey: ["contract-payoff", instrumentId] as const,
    enabled,
    refetchInterval: 10_000,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/markets/instruments/{instrument_id}/payoff", { params: { path: { instrument_id: instrumentId } }, signal })),
  });
}

export function useCandles(instrumentId: string, interval: Schemas["CandleInterval"]) {
  const api = useApi();
  return useQuery({
    queryKey: ["candles", instrumentId, interval] as const,
    refetchInterval: Math.min(INTERVAL_SECONDS[interval] * 1000, 60_000),
    queryFn: async ({ signal }) => {
      const to = new Date();
      // Markets close overnight and at weekends, so look back further than the candles wanted.
      const from = new Date(to.getTime() - INTERVAL_SECONDS[interval] * 1000 * CHART_CANDLES * 4);
      const page = unwrap(
        await api.GET("/v1/markets/candles", {
          params: {
            query: { instrument_id: instrumentId, interval, from: from.toISOString(), to: to.toISOString(), limit: 500 },
          },
          signal,
        }),
      );
      return { ...page, items: page.items.slice(-CHART_CANDLES) };
    },
  });
}

/** `withClosed` adds what the account no longer holds. */
export function usePositions(accountId: string | null, withClosed = false) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["positions", accountId ?? "", withClosed] as const,
    enabled: accountId !== null,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["PositionPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/positions", {
          params: { path: { account_id: accountId! }, query: { limit: 100, ...(withClosed ? { include_closed: true } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useLedgerEntries(accountId: string | null) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["ledger", accountId ?? ""] as const,
    enabled: accountId !== null,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["LedgerEntryPage"]) => page.next_cursor ?? null,
    // Entries are booked a moment after an import or a fill, so keep reading.
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/ledger", {
          params: { path: { account_id: accountId! }, query: { limit: 50, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

/** When each trade of the account settles, newest trade first. */
export function useSettlements(accountId: string, status: Schemas["SettlementStatus"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["settlements", accountId, status] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["SettlementPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/settlements", {
          params: { path: { account_id: accountId }, query: { limit: 20, ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useStatementComparisons(accountId: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["statements", accountId] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["StatementReconciliationPage"]) => page.next_cursor ?? null,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/statement-reconciliations", {
          params: { path: { account_id: accountId }, query: { limit: 20, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

/** One comparison. Its finding is never changed, so it is read once. */
export function useStatementComparison(accountId: string, comparisonId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["statements", accountId, comparisonId] as const,
    staleTime: Infinity,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/statement-reconciliations/{statement_reconciliation_id}", {
          params: { path: { account_id: accountId, statement_reconciliation_id: comparisonId } },
          signal,
        }),
      ),
  });
}

/** What a statement shows that this platform did not do. */
export function useOutsideActivity(accountId: string, status: Schemas["ExternalActivityStatus"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["outside-activity", accountId, status] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["ExternalActivityPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/external-activity", {
          params: { path: { account_id: accountId }, query: { limit: 20, ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useCompareStatement(accountId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["VenueStatement"]; key: string }) =>
      unwrap(
        await api.POST("/v1/accounts/{account_id}/statement-reconciliations", {
          params: { path: { account_id: accountId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSettled: () => Promise.all([["statements", accountId], ["outside-activity", accountId], ["portfolio", accountId]].map((queryKey) => queries.invalidateQueries({ queryKey }))),
  });
}

export function useFxRates(accountId: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["fx-rates", accountId] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["FxRatePage"]) => page.next_cursor ?? null,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/fx-rates", {
          params: { path: { account_id: accountId }, query: { limit: 20, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useRecordFxRate(accountId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["FxRateDraft"]; key: string }) =>
      unwrap(await api.POST("/v1/accounts/{account_id}/fx-rates", { params: { path: { account_id: accountId }, header: { "Idempotency-Key": key } }, body })),
    onSettled: () => Promise.all([["fx-rates", accountId], ["portfolio", accountId]].map((queryKey) => queries.invalidateQueries({ queryKey }))),
  });
}

export interface ImportUpload {
  accountId: string;
  source: Schemas["ImportSource"];
  file: File;
  /** Which column is which, for a file of a broker other than Zerodha. */
  mapping?: Schemas["ImportMapping"] | undefined;
  key: string;
}

/** Read the columns of a trade file of any broker. Nothing is stored. */
export function useReadImportColumns() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ source, file }: Pick<ImportUpload, "source" | "file">) =>
      unwrap(
        await api.POST("/v1/imports/columns", {
          body: { source, file: file as unknown as string },
          bodySerializer(body) {
            const form = new FormData();
            form.set("source", body.source);
            form.set("file", body.file as unknown as Blob, file.name);
            return form;
          },
        }),
      ),
  });
}

async function sha256(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Send a file for preview. Nothing is added to the account until the import is confirmed. */
export function useCreateImport() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ accountId, source, file, mapping, key }: ImportUpload) => {
      // Announced first, so that a file that is cut off or changed on the way is not read.
      const announced = unwrap(
        await api.POST("/v1/imports/upload-sessions", {
          body: { account_id: accountId, source, file_sha256: await sha256(file), file_bytes: file.size },
        }),
      );
      return unwrap(
        await api.POST("/v1/imports", {
          params: { header: { "Idempotency-Key": key } },
          // The generated type describes the file as text; it is sent as the file itself.
          body: { account_id: accountId, source, file: file as unknown as string, upload_token: announced.upload_token, ...(mapping ? { mapping: JSON.stringify(mapping) } : {}) },
          bodySerializer(body) {
            const form = new FormData();
            form.set("account_id", body.account_id);
            form.set("source", body.source);
            if (body.mapping) form.set("mapping", body.mapping);
            if (body.upload_token) form.set("upload_token", body.upload_token);
            form.set("file", body.file as unknown as Blob, file.name);
            return form;
          },
        }),
      );
    },
  });
}

export function useConfirmImport() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ importId, key }: { importId: string; key: string }) =>
      unwrap(
        await api.POST("/v1/imports/{import_id}/confirm", {
          params: { path: { import_id: importId }, header: { "Idempotency-Key": key } },
        }),
      ),
    onSettled: () => queries.invalidateQueries(),
  });
}

/** The account's limits, or null when none were ever set. */
export function useRiskPolicy(accountId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["risk-policy", accountId] as const,
    queryFn: async ({ signal }) => {
      try {
        return unwrap(await api.GET("/v1/risk/policies/{account_id}", { params: { path: { account_id: accountId } }, signal }));
      } catch (error) {
        if (isProblem(error, "NOT_FOUND")) return null;
        throw error;
      }
    },
  });
}

/** Today's loss and the fall from the peak against the limits. Null when no limits are set. */
export function useRiskStatus(accountId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["risk-status", accountId] as const,
    queryFn: async ({ signal }) => {
      try {
        return unwrap(await api.GET("/v1/risk/status/{account_id}", { params: { path: { account_id: accountId } }, signal }));
      } catch (error) {
        if (isProblem(error, "NOT_FOUND")) return null;
        throw error;
      }
    },
    refetchInterval: LIVE_MS,
  });
}

/** Losing trades in a row and until when they pause the account. Null when no limits are set. */
export function useRiskPauses(accountId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["risk-pauses", accountId] as const,
    queryFn: async ({ signal }) => {
      try {
        return unwrap(await api.GET("/v1/risk/pauses/{account_id}", { params: { path: { account_id: accountId } }, signal }));
      } catch (error) {
        if (isProblem(error, "NOT_FOUND")) return null;
        throw error;
      }
    },
    refetchInterval: LIVE_MS,
  });
}

/**
 * Careful limits for an account that has none, worked out by the risk service. With an
 * `amount` they leave room for one order of that size. Asking sets nothing.
 */
export function useRiskLimitSuggestion(accountId: string, { amount, enabled }: { amount: string | null; enabled: boolean }) {
  const api = useApi();
  return useQuery({
    queryKey: ["risk-limit-suggestion", accountId, amount] as const,
    enabled,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/risk/policies/{account_id}/suggestion", {
          params: { path: { account_id: accountId }, query: amount === null ? {} : { amount } },
          signal,
        }),
      ),
  });
}

/** Limits as they are sent: what was answered as "not set" is left out. */
function limitsToSend(limits: Schemas["RiskLimits"]): Schemas["RiskLimits"] {
  return Object.fromEntries(Object.entries(limits).filter(([, value]) => value !== null)) as Schemas["RiskLimits"];
}

/** Limits that the same confirmation sets first, on an account that had none. */
export interface FirstLimits {
  limits: Schemas["RiskLimits"];
  key: string;
}

/** Sets the first limits of an account. The server refuses when somebody set some meanwhile. */
async function setFirstLimits(api: ApiClient, accountId: string, first: FirstLimits | null): Promise<void> {
  if (!first) return;
  unwrap(
    await api.PUT("/v1/risk/policies/{account_id}", {
      params: { path: { account_id: accountId }, header: { "Idempotency-Key": first.key, "If-Match": '"0"' } },
      body: limitsToSend(first.limits),
    }),
  );
}

/** What a confirmation that may set first limits has to read again, also after it failed half way. */
const AFTER_LIMITS = [["risk-policy"], ["risk-status"], ["risk-pauses"], ["next-steps"]];

/** What holds the person up on this account and what to do about it. With no account it names the first step. */
export function useNextSteps(accountId: string | null, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: ["next-steps", accountId ?? ""] as const,
    enabled,
    refetchInterval: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/assistant/next-steps", { params: { query: accountId ? { account_id: accountId } : {} }, signal })),
  });
}

export function useUpdateRiskPolicy() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    /** `version` is the version being replaced, 0 for the first. The server refuses if it moved on. */
    mutationFn: async (change: { accountId: string; version: number; body: Schemas["RiskLimits"]; key: string }) =>
      unwrap(
        await api.PUT("/v1/risk/policies/{account_id}", {
          params: {
            path: { account_id: change.accountId },
            header: { "Idempotency-Key": change.key, "If-Match": `"${change.version}"` },
          },
          body: limitsToSend(change.body),
        }),
      ),
    onSettled: async (_data, _error, change) => {
      await queries.invalidateQueries({ queryKey: ["risk-policy", change.accountId] });
      await queries.invalidateQueries({ queryKey: ["risk-status", change.accountId] });
      await queries.invalidateQueries({ queryKey: ["risk-pauses", change.accountId] });
      await queries.invalidateQueries({ queryKey: ["next-steps"] });
    },
  });
}

export function useMandates(accountId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["mandates", accountId] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/mandates", { params: { query: { account_id: accountId, limit: 100 } }, signal })).items,
  });
}

export function useDecideMandate() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ mandateId, action, key }: { mandateId: string; action: "approve" | "revoke"; key: string }) => {
      const params = { path: { mandate_id: mandateId }, header: { "Idempotency-Key": key } };
      return action === "approve"
        ? unwrap(await api.POST("/v1/mandates/{mandate_id}/approve", { params }))
        : unwrap(await api.POST("/v1/mandates/{mandate_id}/revoke", { params }));
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["mandates"] }),
  });
}

/** An order's cost and risk preview. It reserves nothing and sends nothing. */
export function usePreviewOrder() {
  const api = useApi();
  return useMutation({
    mutationFn: async (body: Schemas["OrderRequest"]) => unwrap(await api.POST("/v1/orders/preview", { body })),
  });
}

/** Orders that would bring an account to target weights. Asking places and reserves nothing. */
export function useProposeRebalance() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["RebalanceRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/rebalances/proposal", { params: { header: { "Idempotency-Key": key } }, body })),
  });
}

/** Everything that shows orders reads again after one is placed, changed or cancelled. */
function useOrdersChanged(): (order?: Schemas["Order"]) => Promise<void> {
  const queries = useQueryClient();
  return async (order) => {
    if (order) queries.setQueryData(["order", order.order_id], order);
    await queries.invalidateQueries();
  };
}

/**
 * Place an order. The client order ID is also the idempotency key, so sending the same order
 * again can only ever find the first one.
 */
export function useSubmitOrder() {
  const api = useApi();
  const changed = useOrdersChanged();
  return useMutation({
    mutationFn: async (body: Schemas["OrderRequest"]) =>
      unwrap(await api.POST("/v1/orders", { params: { header: { "Idempotency-Key": body.client_order_id } }, body })),
    onSettled: (order) => void changed(order),
  });
}

/** Look for an order by the ID this client gave it. Null when the order manager has none. */
export function useFindOrder() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ accountId, clientOrderId }: { accountId: string; clientOrderId: string }) => {
      const page = unwrap(await api.GET("/v1/orders", { params: { query: { account_id: accountId, limit: 200 } } }));
      return page.items.find((order) => order.intent.client_order_id === clientOrderId) ?? null;
    },
  });
}

export function useOrder(orderId: string) {
  const api = useApi();
  return useQuery<Schemas["Order"]>({
    queryKey: ["order", orderId],
    // An open order is followed closely; a finished one no longer changes.
    refetchInterval: (query) => (query.state.data && !OPEN_ORDER_STATES.has(query.state.data.state) ? false : 2_000),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/orders/{order_id}", { params: { path: { order_id: orderId } }, signal })),
  });
}

export function useOrderHistory(accountId: string, state: Schemas["OrderState"] | "", botId = "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["order-history", accountId, state, botId] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["OrderPage"]) => page.next_cursor ?? null,
    // Followed closely while anything is open, so a cancel or an emergency stop shows quickly.
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) => page.items.some((order) => OPEN_ORDER_STATES.has(order.state))) ? 2_000 : LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/orders", {
          params: {
            query: { account_id: accountId, limit: 25, ...(state ? { state } : {}), ...(botId ? { bot_id: botId } : {}), ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
  });
}

export function useCostSummary(accountId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["cost-summary", accountId] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/tca/summary", { params: { query: { account_id: accountId } }, signal })),
  });
}

/** What an imported history shows. `from` null describes all of it. */
export function useTradeCheckup(accountId: string, from: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["trade-checkup", accountId, from] as const,
    // Past trades change only with an import, but their charges are worked out shortly after it.
    refetchInterval: 60_000,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/trade-checkup", {
          params: { path: { account_id: accountId }, query: from ? { from } : {} },
          signal,
        }),
      ),
  });
}

export function useCostReports(accountId: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["cost-reports", accountId] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["TcaReportPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/tca/orders", {
          params: { query: { account_id: accountId, limit: 50, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useCancelOrder() {
  const api = useApi();
  const changed = useOrdersChanged();
  return useMutation({
    mutationFn: async ({ orderId, key }: { orderId: string; key: string }) =>
      unwrap(
        await api.POST("/v1/orders/{order_id}/cancel", {
          params: { path: { order_id: orderId }, header: { "Idempotency-Key": key } },
        }),
      ),
    onSettled: (order) => void changed(order),
  });
}

/** Change an open order. The answer is a new order with its own risk check. */
export function useReplaceOrder() {
  const api = useApi();
  const changed = useOrdersChanged();
  return useMutation({
    mutationFn: async ({ orderId, body, key }: { orderId: string; body: Schemas["OrderReplace"]; key: string }) =>
      unwrap(
        await api.POST("/v1/orders/{order_id}/replace", {
          params: { path: { order_id: orderId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSettled: (order) => void changed(order),
  });
}

export function useDecisionPassport(decisionId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["decision", decisionId] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/decisions/{decision_id}/passport", { params: { path: { decision_id: decisionId } }, signal })),
  });
}

export function useDecisionTimeline(decisionId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["decision-timeline", decisionId] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/decisions/{decision_id}/timeline", { params: { path: { decision_id: decisionId } }, signal })),
  });
}

export function useCreateExport(decisionId: string) {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["PassportExportRequest"]; key: string }) =>
      unwrap(
        await api.POST("/v1/decisions/{decision_id}/exports", {
          params: { path: { decision_id: decisionId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
  });
}

export function useExport(exportId: string) {
  const api = useApi();
  return useQuery<Schemas["PassportExport"]>({
    queryKey: ["export", exportId],
    enabled: exportId !== "",
    refetchInterval: (query) => (query.state.data && query.state.data.status !== "QUEUED" ? false : 1_500),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/exports/{export_id}", { params: { path: { export_id: exportId } }, signal })),
  });
}

/** Read the signed file back and have its hashes, order and signatures checked. */
export function useVerifyExport() {
  const api = useApi();
  return useMutation({
    mutationFn: async (exportId: string) => {
      const manifest = unwrap(
        await api.GET("/v1/exports/{export_id}/files/{export_format}", {
          params: { path: { export_id: exportId, export_format: "JSON_MANIFEST" } },
        }),
      );
      return unwrap(await api.POST("/v1/passport/verify", { body: manifest as Schemas["PassportManifest"] }));
    },
  });
}

/** Have a record somebody was given checked, exactly as it stands in its file. Needs no account. */
export function useCheckRecord() {
  const api = useApi();
  return useMutation({
    mutationFn: async (file: string) =>
      unwrap(
        await api.POST("/v1/passport/verify", {
          // The generated type describes the parsed file. The text goes out untouched: reading and writing it again could hide a change.
          body: file as unknown as Schemas["PassportManifest"],
          bodySerializer: (body) => body as unknown as string,
          headers: { "Content-Type": "application/json" },
        }),
      ),
  });
}

/** The outside programs that may send signals for the person's accounts. */
export function useSignalSources() {
  const api = useApi();
  return useQuery({
    queryKey: ["signal-sources"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/signal-sources", { signal })).items,
  });
}

/** The newest signals of one source, read again every ten seconds while they are looked at. */
export function useSignals(sourceId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["signals", sourceId] as const,
    refetchInterval: 10_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/signals", { params: { query: { source_id: sourceId, limit: 25 } }, signal })).items,
  });
}

export type SignalSourceChange =
  | { change: "create"; body: Schemas["SignalSourceCreate"] }
  | { change: "key"; sourceId: string; body: Schemas["SignalKeyCreate"] }
  | { change: "revoke"; sourceId: string };

export function useChangeSignalSource() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ key, ...asked }: SignalSourceChange & { key: string }) => {
      const header = { "Idempotency-Key": key };
      if (asked.change === "create") return unwrap(await api.POST("/v1/signal-sources", { params: { header }, body: asked.body }));
      const path = { source_id: asked.sourceId };
      return asked.change === "key"
        ? unwrap(await api.POST("/v1/signal-sources/{source_id}/keys", { params: { header, path }, body: asked.body }))
        : unwrap(await api.POST("/v1/signal-sources/{source_id}/revoke", { params: { header, path } }));
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["signal-sources"] }),
  });
}

/** The answer has the secret address of the new source. It is kept nowhere but on this screen. */
export function useCreateTradingViewSource() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: async ({ key, body }: { key: string; body: Schemas["TradingViewSourceCreate"] }) =>
      unwrap(await api.POST("/v1/signal-sources/tradingview", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["signal-sources"] }),
  });
}

export function useStrategies() {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["strategies"] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["StrategyPage"]) => page.next_cursor ?? null,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/strategies", { params: { query: { limit: 50, ...(pageParam ? { cursor: pageParam } : {}) } }, signal }),
      ),
  });
}

export function useStrategy(strategyId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["strategy", strategyId] as const,
    enabled: strategyId !== "",
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/strategies/{strategy_id}", { params: { path: { strategy_id: strategyId } }, signal })),
  });
}

/** The templates, with the markets and objectives a strategy's goal may name. */
export function useStrategyTemplates() {
  const api = useApi();
  return useQuery({
    queryKey: ["strategy-templates"] as const,
    staleTime: 3_600_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/strategy-templates", { signal })),
  });
}

/** Have rules or a description checked and read back. Nothing is saved. */
export function usePreviewStrategy() {
  const api = useApi();
  return useMutation({
    mutationFn: async (body: Schemas["StrategyPreviewRequest"]) => unwrap(await api.POST("/v1/strategies/preview", { body })),
  });
}

/** A grid's range, levels and amount from past candles and costs. Asked for by a button, so nothing is fetched unasked. */
export function useSuggestGridRange() {
  const api = useApi();
  return useMutation({
    mutationFn: async (query: { instrument_id: string; interval: Schemas["CandleInterval"]; amount: string }) =>
      unwrap(await api.GET("/v1/grid-suggestion", { params: { query } })),
  });
}

export function useCreateStrategy() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["StrategyCreate"]; key: string }) =>
      unwrap(await api.POST("/v1/strategies", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["strategies"] }),
  });
}

/** Freeze rules as a version. A version never changes; new rules make a new one. */
export function useCreateStrategyVersion(strategyId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["StrategyVersionCreate"]; key: string }) =>
      unwrap(
        await api.POST("/v1/strategies/{strategy_id}/versions", {
          params: { path: { strategy_id: strategyId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSettled: async () => {
      await queries.invalidateQueries({ queryKey: ["strategy", strategyId] });
      await queries.invalidateQueries({ queryKey: ["strategies"] });
    },
  });
}

export function useSuspendStrategy(strategyId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async (key: string) =>
      unwrap(
        await api.POST("/v1/strategies/{strategy_id}/suspend", {
          params: { path: { strategy_id: strategyId }, header: { "Idempotency-Key": key } },
        }),
      ),
    onSettled: () => queries.invalidateQueries({ queryKey: ["strategy", strategyId] }),
  });
}

/** After a decision, every place that says which version bots may follow is asked again. */
function useApprovalChanged(strategyId: string) {
  const queries = useQueryClient();
  return () => Promise.all([["strategy", strategyId], ["strategies"], ["strategy-version"]].map((queryKey) => queries.invalidateQueries({ queryKey })));
}

export function useDecideVersion(strategyId: string) {
  const api = useApi();
  const onSettled = useApprovalChanged(strategyId);
  return useMutation({
    mutationFn: async ({ versionId, body, key }: { versionId: string; body: Schemas["StrategyVersionDecision"]; key: string }) =>
      unwrap(
        await api.POST("/v1/strategy-versions/{strategy_version_id}/decision", {
          params: { path: { strategy_version_id: versionId }, header: { "Idempotency-Key": key } },
          body,
        }),
      ),
    onSettled,
  });
}

export function useRollBack(strategyId: string) {
  const api = useApi();
  const onSettled = useApprovalChanged(strategyId);
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["StrategyRollback"]; key: string }) =>
      unwrap(await api.POST("/v1/strategies/{strategy_id}/rollback", { params: { path: { strategy_id: strategyId }, header: { "Idempotency-Key": key } }, body })),
    onSettled,
  });
}

export function useCostModels() {
  const api = useApi();
  return useQuery({
    queryKey: ["cost-models"] as const,
    staleTime: 3_600_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/cost-models", { signal })).items,
  });
}

const ACTIVE_BACKTEST: ReadonlySet<Schemas["Backtest"]["status"]> = new Set(["QUEUED", "RUNNING"]);

export function useBacktests(strategyId: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["backtests", strategyId] as const,
    enabled: strategyId !== "",
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["BacktestPage"]) => page.next_cursor ?? null,
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) => page.items.some((item) => ACTIVE_BACKTEST.has(item.status))) ? 2_000 : false,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/backtests", {
          params: { query: { strategy_id: strategyId, limit: 25, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

const ACTIVE_EVALUATION: ReadonlySet<Schemas["ExperimentResult"]["status"]> = new Set(["REGISTERED", "RUNNING"]);

/** Every final check of a strategy, newest first, also the failed ones. */
export function useEvaluations(strategyId: string) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["evaluations", strategyId] as const,
    enabled: strategyId !== "",
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["ExperimentResultPage"]) => page.next_cursor ?? null,
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) => page.items.some((item) => ACTIVE_EVALUATION.has(item.status))) ? 2_000 : false,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/research/evaluations", {
          params: { query: { strategy_id: strategyId, limit: 25, ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useEvaluation(evaluationId: string) {
  const api = useApi();
  return useQuery<Schemas["ExperimentResult"]>({
    queryKey: ["evaluation", evaluationId],
    refetchInterval: (query) => (query.state.data && !ACTIVE_EVALUATION.has(query.state.data.status) ? false : 1_500),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/research/evaluations/{evaluation_id}", { params: { path: { evaluation_id: evaluationId } }, signal })),
  });
}

/** Fixes the plan and starts its only run. It also closes the period to every later test. */
export function useCreateEvaluation() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["ExperimentProtocol"]; key: string }) =>
      unwrap(await api.POST("/v1/research/evaluations", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: () => Promise.all([["evaluations"], ["strategy"], ["version-comparison"]].map((queryKey) => queries.invalidateQueries({ queryKey }))),
  });
}

export function useVersionComparison(strategyId: string, from: string, to: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["version-comparison", strategyId, from, to] as const,
    enabled: from !== "" && to !== "" && from !== to,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/strategies/{strategy_id}/versions/compare", {
          params: { path: { strategy_id: strategyId }, query: { from_version_id: from, to_version_id: to } },
          signal,
        }),
      ),
  });
}

export function useBacktest(backtestId: string) {
  const api = useApi();
  return useQuery<Schemas["Backtest"]>({
    queryKey: ["backtest", backtestId],
    refetchInterval: (query) => (query.state.data && !ACTIVE_BACKTEST.has(query.state.data.status) ? false : 1_500),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/backtests/{backtest_id}", { params: { path: { backtest_id: backtestId } }, signal })),
  });
}

export function useEquityCurve(backtestId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["equity-curve", backtestId] as const,
    staleTime: 3_600_000,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/backtests/{backtest_id}/equity-curve", { params: { path: { backtest_id: backtestId } }, signal })),
  });
}

export function useCreateBacktest() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["BacktestRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/backtests", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: async () => {
      await queries.invalidateQueries({ queryKey: ["backtests"] });
      // A held-out period may have been locked with this run.
      await queries.invalidateQueries({ queryKey: ["strategy"] });
    },
  });
}

export function useOpportunities(accountId: string, decision: Schemas["DecisionCode"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["opportunities", accountId, decision] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["OpportunityPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/opportunities", {
          params: {
            query: { account_id: accountId, limit: 50, ...(decision ? { decision_code: decision } : {}), ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
  });
}

/** Everything behind one evaluated idea. It never changes once recorded. */
export function useOpportunity(candidateId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["opportunity", candidateId] as const,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/opportunities/{candidate_id}/evidence", { params: { path: { candidate_id: candidateId } }, signal })),
  });
}

/** The frozen copy of what one idea was decided on, checked again by the service at every reading. */
export function useOpportunitySnapshot(candidateId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["opportunity-snapshot", candidateId] as const,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/opportunities/{candidate_id}/snapshot", { params: { path: { candidate_id: candidateId } }, signal })),
  });
}

export function useReports() {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["reports"] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["ReportPage"]) => page.next_cursor ?? null,
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) => page.items.some((item) => item.status === "QUEUED" || item.status === "RUNNING")) ? 2_000 : false,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(await api.GET("/v1/reports", { params: { query: { limit: 50, ...(pageParam ? { cursor: pageParam } : {}) } }, signal })),
  });
}

export function useCreateReport() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["ReportRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/reports", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["reports"] }),
  });
}

export function useCreateReplay() {
  const api = useApi();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["ReplayRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/replays", { params: { header: { "Idempotency-Key": key } }, body })),
  });
}

/** Follows a replay until it has finished. One that finished at once is not asked for again. */
export function useReplay(started: Schemas["ScenarioJob"] | undefined) {
  const api = useApi();
  const running = (job: Schemas["ScenarioJob"] | undefined) => job?.status === "QUEUED" || job?.status === "RUNNING";
  return useQuery<Schemas["ScenarioJob"]>({
    queryKey: ["replay", started?.replay_id],
    enabled: running(started),
    refetchInterval: (query) => (query.state.data && !running(query.state.data) ? false : 1_500),
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/replays/{replay_id}", { params: { path: { replay_id: started?.replay_id ?? "" } }, signal })),
  });
}

/** One immutable version and the strategy it belongs to. A saved version never changes. */
export function useStrategyVersion(versionId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["strategy-version", versionId] as const,
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/strategy-versions/{strategy_version_id}", { params: { path: { strategy_version_id: versionId } }, signal })),
  });
}

/** The rules in words of several versions at once, in the order asked. */
export function useStrategyVersions(versionIds: readonly string[]) {
  const api = useApi();
  return useQueries({
    queries: versionIds.map((versionId) => ({
      queryKey: ["strategy-version", versionId] as const,
      queryFn: async ({ signal }: { signal: AbortSignal }) =>
        unwrap(await api.GET("/v1/strategy-versions/{strategy_version_id}", { params: { path: { strategy_version_id: versionId } }, signal })),
    })),
  });
}

export function useBot(botId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["bot", botId] as const,
    refetchInterval: 5_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/bots/{bot_id}", { params: { path: { bot_id: botId } }, signal })),
  });
}

export type BotAction = "start" | "pause" | "resume" | "stop";

export function useControlBot(botId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ action, key }: { action: BotAction; key: string }) =>
      unwrap(
        await api.POST("/v1/bots/{bot_id}/{action}", {
          params: { path: { bot_id: botId, action }, header: { "Idempotency-Key": key } },
        }),
      ),
    onSuccess: (bot) => queries.setQueryData(["bot", botId], bot),
    onSettled: async () => {
      await queries.invalidateQueries({ queryKey: ["bot", botId] });
      await queries.invalidateQueries({ queryKey: ["bots"] });
      await queries.invalidateQueries({ queryKey: ["order-history"] });
    },
  });
}

export interface BotSetup {
  mandate: Schemas["MandateCreate"];
  /** False in an organisation, where a second person approves. */
  approve: boolean;
  bot: Omit<Schemas["BotCreate"], "mandate_id">;
  /** One key for each of the three steps, so that asking again never does a step twice. */
  keys: { propose: string; approve: string; create: string };
}

/**
 * Propose the bot's bounds, approve them when the person may, then create the bot stopped.
 * If the bot itself is refused, its permission is withdrawn: none is left without a bot.
 */
export function useSetUpBot() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ mandate, approve, bot, keys: use }: BotSetup) => {
      const proposed = unwrap(await api.POST("/v1/mandates", { params: { header: { "Idempotency-Key": use.propose } }, body: mandate }));
      const path = { mandate_id: proposed.mandate_id };
      if (approve) unwrap(await api.POST("/v1/mandates/{mandate_id}/approve", { params: { path, header: { "Idempotency-Key": use.approve } } }));
      try {
        return unwrap(
          await api.POST("/v1/bots", { params: { header: { "Idempotency-Key": use.create } }, body: { ...bot, mandate_id: proposed.mandate_id } }),
        );
      } catch (error) {
        // A lost connection or a server fault leaves the outcome open: the same keys settle it.
        if (error instanceof ApiProblemError && error.status < 500) {
          await api.POST("/v1/mandates/{mandate_id}/revoke", { params: { path, header: { "Idempotency-Key": newIdempotencyKey() } } });
        }
        throw error;
      }
    },
    onSettled: async () => {
      await queries.invalidateQueries({ queryKey: ["bots"] });
      await queries.invalidateQueries({ queryKey: ["mandates"] });
    },
  });
}

export function useAlerts(status: Schemas["AlertStatus"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["alerts", status] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["AlertPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/alerts", {
          params: { query: { limit: 25, ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

/** Prices this person asked to watch that were reached. Kept under "alerts", because the live hint for both is the same. */
export function usePriceNotices(status: Schemas["AlertStatus"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["alerts", "notices", status] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["PriceNoticePage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/price-notices", {
          params: { query: { limit: 25, ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useAcknowledgeNotice() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ noticeId, key }: { noticeId: string; key: string }) =>
      unwrap(await api.POST("/v1/price-notices/{notice_id}/acknowledge", { params: { path: { notice_id: noticeId }, header: { "Idempotency-Key": key } } })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["alerts"] }),
  });
}

/** What needs attention about an account, such as a reached loss limit. Kept under "alerts" for the same reason. */
export function useAccountNotices(status: Schemas["AlertStatus"] | "") {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["alerts", "accounts", status] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["AccountNoticePage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/account-notices", {
          params: { query: { limit: 25, ...(status ? { status } : {}), ...(pageParam ? { cursor: pageParam } : {}) } },
          signal,
        }),
      ),
  });
}

export function useAcknowledgeAccountNotice() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ noticeId, key }: { noticeId: string; key: string }) =>
      unwrap(await api.POST("/v1/account-notices/{notice_id}/acknowledge", { params: { path: { notice_id: noticeId }, header: { "Idempotency-Key": key } } })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["alerts"] }),
  });
}

/** How many open alerts, account notices and reached prices wait to be seen. Without all three answers there is no number. */
export function useAlertCount() {
  const api = useApi();
  return useQuery({
    queryKey: ["alerts", "count"] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) => {
      const params = { query: { status: "OPEN" as const, limit: 1 } };
      const [alerts, prices, accounts] = await Promise.all([
        api.GET("/v1/alerts", { params, signal }),
        api.GET("/v1/price-notices", { params, signal }),
        api.GET("/v1/account-notices", { params, signal }),
      ]);
      return unwrap(alerts).unacknowledged_count + unwrap(prices).unacknowledged_count + unwrap(accounts).unacknowledged_count;
    },
  });
}

export function useAcknowledgeAlert() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ alertId, key }: { alertId: string; key: string }) =>
      unwrap(await api.POST("/v1/alerts/{alert_id}/acknowledge", { params: { path: { alert_id: alertId }, header: { "Idempotency-Key": key } } })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["alerts"] }),
  });
}

export function useJournalNotes(accountId: string, { orderId, tag }: { orderId: string; tag: string }) {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["journal", accountId, orderId, tag] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["JournalNotePage"]) => page.next_cursor ?? null,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(
        await api.GET("/v1/journal/notes", {
          params: {
            query: { account_id: accountId, limit: 25, ...(orderId ? { order_id: orderId } : {}), ...(tag ? { tag } : {}), ...(pageParam ? { cursor: pageParam } : {}) },
          },
          signal,
        }),
      ),
  });
}

export type NoteChange =
  | { kind: "write"; body: Schemas["JournalNoteDraft"] }
  | { kind: "change"; noteId: string; version: number; body: Schemas["JournalNoteChange"] }
  | { kind: "remove"; noteId: string; version: number };

/** Write, change or remove a note. A change names the version it was made on, so no one's edit is lost. */
export function useSaveNote() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ change, key }: { change: NoteChange; key: string }): Promise<void> => {
      if (change.kind === "write") {
        unwrap(await api.POST("/v1/journal/notes", { params: { header: { "Idempotency-Key": key } }, body: change.body }));
        return;
      }
      const params = { path: { note_id: change.noteId }, header: { "Idempotency-Key": key, "If-Match": `"${change.version}"` } };
      if (change.kind === "change") unwrap(await api.PATCH("/v1/journal/notes/{note_id}", { params, body: change.body }));
      else unwrap(await api.DELETE("/v1/journal/notes/{note_id}", { params }));
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["journal"] }),
  });
}

export function useWatchlists() {
  const api = useApi();
  return useQuery({
    queryKey: ["watchlists"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/markets/watchlists", { signal })).items,
  });
}

export type WatchlistChange =
  | { kind: "create"; body: Schemas["WatchlistInput"] }
  | { kind: "replace"; list: Schemas["Watchlist"]; body: Schemas["WatchlistInput"] }
  | { kind: "delete"; list: Schemas["Watchlist"] };

export function useChangeWatchlist() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ change, key }: { change: WatchlistChange; key: string }): Promise<void> => {
      const header = { "Idempotency-Key": key };
      if (change.kind === "create") {
        unwrap(await api.POST("/v1/markets/watchlists", { params: { header }, body: change.body }));
        return;
      }
      const path = { watchlist_id: change.list.watchlist_id };
      if (change.kind === "delete") unwrap(await api.DELETE("/v1/markets/watchlists/{watchlist_id}", { params: { path, header } }));
      else
        unwrap(
          await api.PUT("/v1/markets/watchlists/{watchlist_id}", {
            params: { path, header: { ...header, "If-Match": `"${change.list.version}"` } },
            body: change.body,
          }),
        );
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["watchlists"] }),
  });
}

export function usePriceAlerts() {
  const api = useApi();
  return useInfiniteQuery({
    queryKey: ["price-alerts"] as const,
    initialPageParam: null as string | null,
    getNextPageParam: (page: Schemas["PriceAlertPage"]) => page.next_cursor ?? null,
    refetchInterval: LIVE_MS,
    queryFn: async ({ pageParam, signal }) =>
      unwrap(await api.GET("/v1/markets/price-alerts", { params: { query: { limit: 50, ...(pageParam ? { cursor: pageParam } : {}) } }, signal })),
  });
}

export type AlertChange = { kind: "create"; body: Schemas["PriceAlertInput"] } | { kind: "rearm" | "delete"; id: string };

export function useChangeAlert() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ change, key }: { change: AlertChange; key: string }): Promise<void> => {
      const header = { "Idempotency-Key": key };
      if (change.kind === "create") {
        unwrap(await api.POST("/v1/markets/price-alerts", { params: { header }, body: change.body }));
        return;
      }
      const path = { price_alert_id: change.id };
      if (change.kind === "delete") unwrap(await api.DELETE("/v1/markets/price-alerts/{price_alert_id}", { params: { path, header } }));
      else unwrap(await api.POST("/v1/markets/price-alerts/{price_alert_id}/rearm", { params: { path, header }, body: {} }));
    },
    onSettled: () => queries.invalidateQueries({ queryKey: ["price-alerts"] }),
  });
}

export function useAssistantAgents() {
  const api = useApi();
  return useQuery({
    queryKey: ["assistant-agents"] as const,
    staleTime: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/assistant/agents", { signal })),
  });
}

export function useAssistantUsage() {
  const api = useApi();
  return useQuery({
    queryKey: ["assistant-usage"] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/assistant/usage", { signal })),
  });
}

export function useAskAssistant() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["AssistantRunRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/assistant/runs", { params: { header: { "Idempotency-Key": key } }, body })),
    onSettled: () => queries.invalidateQueries({ queryKey: ["assistant-usage"] }),
  });
}

export function useCorporateActions(instrumentId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["corporate-actions", instrumentId] as const,
    staleTime: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/markets/corporate-actions", { params: { query: { instrument_id: instrumentId } }, signal })).items,
  });
}

export type CorporateActionChange = { kind: "record"; body: Schemas["CorporateActionInput"] } | { kind: "remove"; id: string };

export function useChangeCorporateAction(instrumentId: string) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ change, key }: { change: CorporateActionChange; key: string }): Promise<void> => {
      const header = { "Idempotency-Key": key };
      if (change.kind === "record") unwrap(await api.POST("/v1/markets/corporate-actions", { params: { header }, body: change.body }));
      else unwrap(await api.DELETE("/v1/markets/corporate-actions/{corporate_action_id}", { params: { path: { corporate_action_id: change.id }, header } }));
    },
    // The ledger books it a moment later, so what an account holds is fetched again when it is next shown.
    onSettled: () =>
      Promise.all([["corporate-actions", instrumentId], ["positions"], ["portfolio"], ["ledger"]].map((queryKey) => queries.invalidateQueries({ queryKey }))),
  });
}

/** Several instruments over the same time, so that their charts line up. */
export function useCandleSeries(ids: readonly string[], interval: Schemas["CandleInterval"]) {
  const api = useApi();
  return useQuery<Schemas["CandleSeriesSet"]>({
    queryKey: ["candle-series", ids, interval] as const,
    enabled: ids.length > 0,
    refetchInterval: Math.min(INTERVAL_SECONDS[interval] * 1000, 60_000),
    // The charts stay while one is added or removed.
    placeholderData: (previous, query) => (query?.queryKey[2] === interval ? previous : undefined),
    queryFn: async ({ signal }) => {
      const to = new Date();
      const from = new Date(to.getTime() - INTERVAL_SECONDS[interval] * 1000 * CHART_CANDLES * 4);
      return unwrap(
        await api.GET("/v1/markets/candles/compare", {
          params: { query: { instrument_ids: [...ids], interval, from: from.toISOString(), to: to.toISOString(), limit: 500 } },
          // The contract takes one comma-separated value, not a repeated parameter.
          querySerializer: { array: { style: "form", explode: false } },
          signal,
        }),
      );
    },
  });
}

/** Trend, indicators, how instruments move together and their events, over the latest finished candles. */
export function useMarketContext(ids: readonly string[], interval: Schemas["CandleInterval"]) {
  const api = useApi();
  return useQuery({
    queryKey: ["market-context", ids, interval] as const,
    enabled: ids.length > 0,
    // Only a finished candle changes the answer.
    refetchInterval: Math.max(INTERVAL_SECONDS[interval] * 1000, 60_000),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/market-context", {
          params: { query: { instrument_ids: [...ids], interval } },
          querySerializer: { array: { style: "form", explode: false } },
          signal,
        }),
      ),
  });
}

export function useNews(instrumentId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["news", instrumentId] as const,
    enabled: instrumentId !== null,
    staleTime: 300_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/markets/news", { params: { query: { instrument_id: instrumentId!, limit: 10 } }, signal })),
  });
}

/** What every bot really brought, next to holding and cash. It is measured every 15 minutes, so a look a minute is plenty. */
export function useBotTrackRecord(accountId: string | null) {
  const api = useApi();
  return useQuery({
    queryKey: ["bot-track-record", accountId] as const,
    enabled: accountId !== null,
    refetchInterval: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/bot-track-record", { params: { query: { account_id: accountId! } }, signal })),
  });
}

/** What the watch on real price gaps has found. Nothing is available to a workspace without the permission. */
export function usePriceGapWatch() {
  const api = useApi();
  return useQuery({
    queryKey: ["price-gap-watch"] as const,
    refetchInterval: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/markets/price-gap-watch", { signal })),
  });
}

/** The newest comparison of an order with the ledger's books, which is the one that stands. Null before there is one. */
export function useOrderReconciliation(accountId: string, orderId: string) {
  const api = useApi();
  return useQuery({
    queryKey: ["order-books", accountId, orderId] as const,
    refetchInterval: LIVE_MS,
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/v1/accounts/{account_id}/reconciliations", {
          params: { path: { account_id: accountId }, query: { order_id: orderId, limit: 1 } },
          signal,
        }),
      ).items[0] ?? null,
  });
}

export function useEligibility() {
  const api = useApi();
  return useQuery({
    queryKey: ["eligibility"] as const,
    staleTime: 60_000,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/eligibility", { signal })),
  });
}

/** Both days are included and counted in UTC. */
export function useUsage(period: { from: string; to: string }) {
  const api = useApi();
  return useQuery({
    queryKey: ["usage", period.from, period.to] as const,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/usage", { params: { query: period }, signal })),
  });
}

export function useCreateGuidedStart() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ body, key }: { body: Schemas["GuidedStartRequest"]; key: string }) =>
      unwrap(await api.POST("/v1/guided-start/plans", { params: { header: { "Idempotency-Key": key } }, body })),
    onSuccess: () => {
      void queries.invalidateQueries({ queryKey: ["guided-starts"] });
      void queries.invalidateQueries({ queryKey: ["next-steps"] });
    },
  });
}

/** The person's own guided starts, newest first, so that one that was left can be gone on with. */
export function useGuidedStarts(enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: ["guided-starts"] as const,
    enabled,
    queryFn: async ({ signal }) => unwrap(await api.GET("/v1/guided-start/plans", { signal })).items,
  });
}

/** The autopilot decides once a day; the page asks often enough to show that soon. */
const AUTOPILOT_MS = 60_000;

/** A guided start, asked again while its tests run and while it runs by itself. */
export function useGuidedStart(planId: string | null) {
  const api = useApi();
  return useQuery<Schemas["GuidedStartPlan"]>({
    queryKey: ["guided-start", planId],
    enabled: planId !== null,
    refetchInterval: (query) => {
      const plan = query.state.data;
      if (!plan || plan.status === "TESTING") return 1_500;
      return plan.autopilot?.status === "ON" ? AUTOPILOT_MS : false;
    },
    queryFn: async ({ signal }) =>
      unwrap(await api.GET("/v1/guided-start/plans/{guided_start_id}", { params: { path: { guided_start_id: planId! } }, signal })),
  });
}

export const GUIDED_NOTE = "Approved in the guided start.";
export const GUIDED_PRACTICE_NOTE = "Practice run: these rules did not pass the research gate.";

export interface GuidedBotSetup {
  /** Set first when the account had no limits and the person confirmed these. */
  firstLimits: FirstLimits | null;
  /** The version the person read and agreed to, named by its hash. */
  version: { id: string; specHash: string };
  /** True when the rules did not pass their test and the person chose to run them as practice. */
  practice: boolean;
  mandate: Schemas["MandateCreate"];
  bot: Omit<Schemas["BotCreate"], "mandate_id">;
  /** One key for each step, so that asking again never does a step twice. */
  keys: { decide: string; propose: string; approve: string; create: string; start: string };
}

/**
 * The person's own steps after a guided start, in order: approve the version they read,
 * propose and approve the bot's bounds, create the bot, start it. Each step is the same
 * operation the Strategies, Risk and Bots screens use. A bot that was created but could
 * not be started is returned with the reason, never left unsaid.
 */
export function useStartGuidedBot() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ firstLimits, version, practice, mandate, bot, keys: use }: GuidedBotSetup): Promise<{ bot: Schemas["Bot"]; notStarted: unknown }> => {
      await setFirstLimits(api, mandate.account_id, firstLimits);
      unwrap(
        await api.POST("/v1/strategy-versions/{strategy_version_id}/decision", {
          params: { path: { strategy_version_id: version.id }, header: { "Idempotency-Key": use.decide } },
          // The approval record says what was approved: rules that passed, or rules run as practice although they did not.
          body: { spec_hash: version.specHash, decision: "APPROVE", note: practice ? GUIDED_PRACTICE_NOTE : GUIDED_NOTE },
        }),
      );
      const proposed = unwrap(await api.POST("/v1/mandates", { params: { header: { "Idempotency-Key": use.propose } }, body: mandate }));
      const path = { mandate_id: proposed.mandate_id };
      unwrap(await api.POST("/v1/mandates/{mandate_id}/approve", { params: { path, header: { "Idempotency-Key": use.approve } } }));
      let made: Schemas["Bot"];
      try {
        made = unwrap(await api.POST("/v1/bots", { params: { header: { "Idempotency-Key": use.create } }, body: { ...bot, mandate_id: proposed.mandate_id } }));
      } catch (error) {
        // A refusal leaves no permission without a bot. A lost connection leaves the outcome open: the same keys settle it.
        if (error instanceof ApiProblemError && error.status < 500) {
          await api.POST("/v1/mandates/{mandate_id}/revoke", { params: { path, header: { "Idempotency-Key": newIdempotencyKey() } } });
        }
        throw error;
      }
      try {
        const started = unwrap(
          await api.POST("/v1/bots/{bot_id}/{action}", { params: { path: { bot_id: made.bot_id, action: "start" }, header: { "Idempotency-Key": use.start } } }),
        );
        return { bot: started, notStarted: null };
      } catch (error) {
        return { bot: made, notStarted: error };
      }
    },
    onSettled: async () => {
      await Promise.all([...AFTER_LIMITS, ["bots"], ["mandates"], ["strategies"], ["strategy"], ["strategy-version"]].map((queryKey) => queries.invalidateQueries({ queryKey })));
    },
  });
}

/** What a permission allows, for comparing two of them. The order of its lists has no meaning. */
function termsOf(terms: Schemas["MandateCreate"]): string {
  const { account_id, mode, max_capital, max_loss, expires_at } = terms;
  return JSON.stringify([
    account_id, mode, Number.isNaN(Date.parse(expires_at)) ? expires_at : new Date(expires_at).toISOString(),
    max_capital.currency, max_capital.amount, max_loss.currency, max_loss.amount,
    [...terms.strategy_version_ids].sort(), [...terms.instrument_ids].sort(),
  ]);
}

/** True for a bot that was created and never started. One that stopped carries the reason. */
export function neverStarted(bot: Schemas["Bot"]): boolean {
  return bot.state === "STOPPED" && !bot.state_reason && !bot.last_decision_at;
}

export interface AutopilotSetup {
  /** Set first when the account had no limits and the person confirmed these. */
  firstLimits: FirstLimits | null;
  planId: string;
  allowPractice: boolean;
  mandate: Schemas["MandateCreate"];
  /** One entry for each strategy the autopilot may name: the version read and agreed to, and its bot. */
  runs: ReadonlyArray<{ specHash: string; note: string; bot: Omit<Schemas["BotCreate"], "mandate_id" | "guided_start_id"> }>;
  /** Each step gets its own key made from this one, so that asking again never does a step twice. */
  key: string;
}

/**
 * The one confirmation of the autopilot, as the person's own steps in order: approve every
 * version they read, propose and approve one set of bounds for all of them, turn the
 * autopilot on, then create and start one bot for each version. The autopilot is on before
 * there is a bot, because a bot of the plan is refused without it.
 *
 * Bots that already exist are kept with their permission, so the same call also finishes a
 * setup that was cut off, also after the page was closed. A bot that ran before is never
 * started here: a person or the platform stopped it for a reason.
 */
export function useStartAutopilot() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ firstLimits, planId, allowPractice, mandate, runs, key }: AutopilotSetup): Promise<{ notStarted: unknown[] }> => {
      await setFirstLimits(api, mandate.account_id, firstLimits);
      const step = (name: string) => ({ "Idempotency-Key": `${key}:${name}` });
      const all = await allBots(api, mandate.account_id);
      const had = all.filter((item) => item.guided_start_id === planId);
      for (const [at, run] of runs.entries()) {
        unwrap(
          await api.POST("/v1/strategy-versions/{strategy_version_id}/decision", {
            params: { path: { strategy_version_id: run.bot.strategy_version_id }, header: step(`decide-${at}`) },
            body: { spec_hash: run.specHash, decision: "APPROVE", note: run.note },
          }),
        );
      }
      let mandateId = had[0]?.mandate_id;
      if (!mandateId) {
        // One approved on an earlier visit that no bot uses yet is taken, not doubled.
        const held = unwrap(await api.GET("/v1/mandates", { params: { query: { account_id: mandate.account_id, limit: 100 } } })).items;
        const wanted = termsOf(mandate);
        mandateId = held.find((item) => item.status === "APPROVED" && termsOf(item.terms) === wanted && !all.some((bot) => bot.mandate_id === item.mandate_id))?.mandate_id;
      }
      if (!mandateId) {
        mandateId = unwrap(await api.POST("/v1/mandates", { params: { header: step("propose") }, body: mandate })).mandate_id;
        unwrap(await api.POST("/v1/mandates/{mandate_id}/approve", { params: { path: { mandate_id: mandateId }, header: step("approve") } }));
      }
      const notStarted: unknown[] = [];
      let made = had.length;
      try {
        unwrap(
          await api.POST("/v1/guided-start/plans/{guided_start_id}/autopilot", {
            params: { path: { guided_start_id: planId }, header: step("autopilot") },
            body: { allow_practice: allowPractice },
          }),
        );
        for (const [at, run] of runs.entries()) {
          let bot = had.find((item) => item.strategy_version_id === run.bot.strategy_version_id);
          if (!bot) {
            bot = unwrap(await api.POST("/v1/bots", { params: { header: step(`create-${at}`) }, body: { ...run.bot, mandate_id: mandateId, guided_start_id: planId } }));
            made += 1;
          }
          if (!neverStarted(bot)) continue;
          try {
            unwrap(await api.POST("/v1/bots/{bot_id}/{action}", { params: { path: { bot_id: bot.bot_id, action: "start" }, header: step(`start-${at}`) } }));
          } catch (error) {
            notStarted.push(error);
          }
        }
      } catch (error) {
        // A refusal leaves no permission without a bot. A lost connection leaves the outcome open: the same keys settle it.
        if (error instanceof ApiProblemError && error.status < 500 && made === 0) {
          await api.POST("/v1/mandates/{mandate_id}/revoke", { params: { path: { mandate_id: mandateId }, header: { "Idempotency-Key": newIdempotencyKey() } } });
        }
        throw error;
      }
      return { notStarted };
    },
    onSettled: async () => {
      await Promise.all(
        [...AFTER_LIMITS, ["guided-start"], ["guided-starts"], ["bots"], ["mandates"], ["strategies"], ["strategy"], ["strategy-version"]].map((queryKey) => queries.invalidateQueries({ queryKey })),
      );
    },
  });
}

export function useTurnOffAutopilot() {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: async ({ planId, key }: { planId: string; key: string }) =>
      unwrap(await api.POST("/v1/guided-start/plans/{guided_start_id}/autopilot/off", { params: { path: { guided_start_id: planId }, header: { "Idempotency-Key": key } } })),
    onSuccess: async () => {
      await Promise.all([["guided-start"], ["guided-starts"], ["bots"], ["bot"], ["next-steps"]].map((queryKey) => queries.invalidateQueries({ queryKey })));
    },
  });
}
