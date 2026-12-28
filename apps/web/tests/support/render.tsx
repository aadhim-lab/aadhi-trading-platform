import { createApiClient } from "@aadhi/contracts";
import { render, type RenderResult } from "@testing-library/react";
import type { QueryClient } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { AccountProvider } from "@/components/shell/account-context";
import { ApiProvider, makeQueryClient } from "@/lib/api";
import { createFakeApi, type FakeApi } from "./fake-api";

/** Render a screen against the stand-in API, through the same typed client the app uses. */
export function renderScreen(ui: ReactElement, api: FakeApi = createFakeApi()): RenderResult & { api: FakeApi; queryClient: QueryClient } {
  window.localStorage.clear();
  const client = createApiClient({ baseUrl: "http://web.test/api", fetch: api.fetch });
  const queryClient = makeQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false, staleTime: 0 }, mutations: { retry: false } });
  const result = render(
    <ApiProvider client={client} queryClient={queryClient}>
      <AccountProvider>{ui}</AccountProvider>
    </ApiProvider>,
  );
  return Object.assign(result, { api, queryClient });
}
