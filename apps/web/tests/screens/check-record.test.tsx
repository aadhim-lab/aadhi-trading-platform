import type { Schemas } from "@aadhi/contracts";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CheckRecordForm } from "@/features/check-record";
import { createFakeApi, type FakeApi } from "../support/fake-api";
import { renderScreen } from "../support/render";

const NOTICE = "Contains figures derived from CoinDCX prices. Not for sharing.";

function event(sequence: number, event_type: Schemas["PassportEventType"], payload: Record<string, unknown>): Schemas["PassportEvent"] {
  return {
    decision_id: "dec_1",
    tenant_id: "ten_1",
    sequence,
    event_type,
    event_time: "2026-12-23T09:30:00Z",
    knowledge_time: "2026-12-23T09:30:00Z",
    payload,
    payload_hash: "a".repeat(64),
    previous_hash: null,
    event_hash: "b".repeat(64),
    schema_version: 1,
    signing_key_id: "pk_1",
    signature: "s",
    simulated: true,
  };
}

function record(candidate: Record<string, unknown> = {}): Schemas["PassportManifest"] {
  return {
    manifest_version: 1,
    decision_id: "dec_1",
    events: [
      event(0, "CANDIDATE_ADMITTED", { side: "BUY", quantity: "25", ...candidate }),
      event(1, "RISK_DECIDED", { outcome: "REJECTED", checks: [{ check: "max_order_notional", passed: false, limit: "100000", observed: "1947201.00" }] }),
      event(2, "DECISION_MADE", { decision_code: "REJECTED", reason_codes: ["RISK_LIMIT"] }),
    ],
    head_hash: "b".repeat(64),
    signing_key_id: "pk_1",
    signature: "s",
    exported_at: "2026-12-24T09:30:00Z",
  };
}

const fileOf = (text: string, name = "record.json") => new File([text], name, { type: "application/json" });
const asked = (api: FakeApi) => api.requests.filter((item) => item.path === "/v1/passport/verify");

function open(verdict?: Partial<Schemas["PassportVerification"]>) {
  const api = createFakeApi();
  if (verdict) api.state.verification = { valid: false, status: "TAMPERED", checked_events: 0, ...verdict };
  renderScreen(<CheckRecordForm />, api);
  return { api, user: userEvent.setup({ applyAccept: false }), input: screen.getByLabelText("Signed record (JSON file)") };
}

describe("checking a record without an account (V3-27.06, V3-27.16)", () => {
  it("says that a genuine record is genuine, what it says and what it does not prove", async () => {
    const { api, user, input } = open();
    await user.upload(input, fileOf(JSON.stringify(record())));
    expect(await screen.findByText("This record is genuine")).toBeInTheDocument();
    expect(screen.getByText("dec_1")).toBeInTheDocument();
    expect(screen.getByText("Decision made")).toBeInTheDocument();
    expect(screen.getByText("Simulated")).toBeInTheDocument();
    expect(screen.getByText(/leave out the bad ones/)).toBeInTheDocument();
    // The figures of a failed check can come from a provider's prices.
    expect(screen.getByText(/0 of 1 checks passed/)).toBeInTheDocument();
    expect(screen.queryByText(/19,47,201/)).not.toBeInTheDocument();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    expect(asked(api)[0]!.body).toEqual(record());
  });

  it.each([
    ["TAMPERED", "This record is not genuine", /altered after it was signed\. The first problem is at step 2\./],
    ["UNKNOWN_KEY", "This record is not genuine", /a key that is not known/],
    ["REVOKED_KEY", "This record cannot be confirmed", /a key that was withdrawn/],
  ] as const)("shows nothing of what a record says when the answer is %s", async (status, title, why) => {
    const { user, input } = open({ status, first_failed_sequence: 1 });
    await user.upload(input, fileOf(JSON.stringify(record())));
    expect(await screen.findByText(title)).toBeInTheDocument();
    expect(screen.getByText(why)).toBeInTheDocument();
    expect(screen.queryByText("This record is genuine")).not.toBeInTheDocument();
    expect(screen.queryByText("dec_1")).not.toBeInTheDocument();
  });

  it("does not send a file that is no record, and forgets the answer about the one before", async () => {
    const { api, user, input } = open();
    await user.upload(input, fileOf(JSON.stringify(record())));
    expect(await screen.findByText("This record is genuine")).toBeInTheDocument();
    for (const text of ["%PDF-1.7", "a,b\n1,2", '{"hello":1}', "null", "x".repeat(512 * 1024 + 1)]) {
      await user.upload(input, fileOf(text));
      expect(await screen.findByText(/This is not a signed record|too large/)).toBeInTheDocument();
      expect(screen.queryByText("This record is genuine")).not.toBeInTheDocument();
    }
    expect(asked(api)).toHaveLength(1);
  });

  it("does not call a record false when it could not be checked", async () => {
    const { api, user, input } = open();
    api.failNext("POST", "/v1/passport/verify", { status: 503, code: "DEPENDENCY_UNAVAILABLE" });
    await user.upload(input, fileOf(JSON.stringify(record())));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("Checking the record")).not.toBeInTheDocument());
    expect(screen.queryByText(/genuine$/)).not.toBeInTheDocument();
  });

  it("shows the line that a price provider requires", async () => {
    const { user, input } = open();
    await user.upload(input, fileOf(JSON.stringify(record({ sharing_notice: NOTICE }))));
    expect(await screen.findByRole("note")).toHaveTextContent(NOTICE);
  });
});
