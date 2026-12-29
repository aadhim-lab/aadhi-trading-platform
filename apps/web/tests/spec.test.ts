import { describe, expect, it } from "vitest";

import { readPath, writePath } from "@/lib/spec";

describe("optional values that belong together", () => {
  it("leaves an empty object when both values of the first target are cleared, which the server reads as none (V3-08.01)", () => {
    const filled = writePath(writePath({ risk: { stop_loss_pct: "10" } }, "risk.first_target.rise_pct", "10"), "risk.first_target.sell_pct", "50");
    expect(readPath(filled, "risk.first_target.sell_pct")).toBe("50");
    const cleared = writePath(writePath(filled, "risk.first_target.rise_pct", undefined), "risk.first_target.sell_pct", undefined);
    expect(cleared).toEqual({ risk: { stop_loss_pct: "10", first_target: {} } });
  });
});
