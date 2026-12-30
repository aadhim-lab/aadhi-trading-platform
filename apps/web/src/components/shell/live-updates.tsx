"use client";

import { unwrap } from "@aadhi/contracts";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { isProblem, useApi } from "@/lib/api";
import { connectLive } from "@/lib/live";
import { keys } from "@/lib/queries";

/** Refreshes the open screen as soon as the server says that something changed. */
export function LiveUpdates() {
  const api = useApi();
  const queries = useQueryClient();
  useEffect(
    () =>
      connectLive({
        ticket: async () => unwrap(await api.POST("/v1/stream/tickets")).ticket,
        signedOut: (error) => isProblem(error, "UNAUTHENTICATED"),
        // Asking who is signed in gives the same answer, and that is what leads to sign-in.
        onSignedOut: () => void queries.invalidateQueries({ queryKey: keys.me }),
        onChanges: (changes) => void queries.invalidateQueries({ predicate: ({ queryKey, state }) => changes.covers(queryKey, Date.now() - state.dataUpdatedAt) }),
      }),
    [api, queries],
  );
  return null;
}
