import { describe, expect, it } from "vitest";
import { receiptActivity } from "./receipts";

describe("Receipt classification", () => {
  it("does not treat submit tool names, prepared output, or failures as confirmed", () => {
    for (const output of [
      { status: "prepared", submitted: false },
      { status: "confirmed" },
      { status: "unavailable" },
    ]) {
      const activity = receiptActivity({
        call_id: "c",
        tool_name: "submit_application",
        input_args: {},
        output_result: output,
      });
      expect(activity.milestone).not.toBe("confirmed");
    }
  });
  it("preserves persisted blocked status even when error text is absent", () => {
    expect(
      receiptActivity({
        call_id: "blocked",
        tool_name: "search_jobs",
        status: "BLOCKED",
        input_args: {},
      }).status,
    ).toBe("blocked");
  });
});
