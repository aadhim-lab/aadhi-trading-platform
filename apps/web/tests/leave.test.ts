import { describe, expect, it, vi } from "vitest";
import { leaveOnce } from "@/lib/leave";

describe("leaving for the sign-in page (V3-04.01)", () => {
  it("starts one page load however many requests are refused, and can leave again after Back", () => {
    const go = vi.fn();
    const leave = leaveOnce(go);
    leave();
    leave();
    leave();
    expect(go).toHaveBeenCalledTimes(1);
    window.dispatchEvent(new Event("pageshow"));
    leave();
    expect(go).toHaveBeenCalledTimes(2);
  });
});
