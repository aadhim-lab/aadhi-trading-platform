import { onlineManager } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { makeQueryClient } from "@/lib/api";

describe("a change made without a connection (V3-04.12)", () => {
  afterEach(() => onlineManager.setOnline(true));

  it("fails at once and is not sent when the connection returns", async () => {
    const send = vi.fn(() => Promise.reject(new TypeError("Failed to fetch")));
    const client = makeQueryClient();
    client.mount();
    onlineManager.setOnline(false);
    const change = client.getMutationCache().build(client, { mutationFn: send });
    await expect(change.execute(undefined)).rejects.toThrow("Failed to fetch");
    expect(send).toHaveBeenCalledTimes(1);
    onlineManager.setOnline(true);
    await client.resumePausedMutations();
    expect(send).toHaveBeenCalledTimes(1);
    client.unmount();
  });
});
