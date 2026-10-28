import type { ToolCallReceipt } from "@/lib/api";
import type { ActivityItem } from "./types";

export function receiptActivity(receipt: ToolCallReceipt): ActivityItem {
  const output =
    receipt.output_result && typeof receipt.output_result === "object"
      ? (receipt.output_result as Record<string, unknown>)
      : {};
  const state = (typeof output.status === "string" ? output.status : "").toLowerCase();
  const blocked =
    receipt.status === "BLOCKED" ||
    ["blocked", "unavailable", "not_configured", "unknown"].includes(state);
  const failed =
    receipt.status === "FAILED" || Boolean(receipt.error) || state === "failed";
  // A tool name or prose cannot prove an employer accepted an application.
  const confirmed =
    state === "submitted" &&
    output.confirmation &&
    typeof output.confirmation === "object";
  return {
    id: receipt.call_id,
    correlation_id: receipt.call_id,
    milestone: confirmed
      ? "confirmed"
      : blocked
        ? "waiting_for_input"
        : receipt.tool_name === "search_jobs"
          ? "searching"
          : "preparing",
    status: failed ? "failed" : blocked ? "blocked" : "succeeded",
    summary: receipt.tool_name.replaceAll("_", " "),
    timestamp: receipt.executed_at
      ? new Date(receipt.executed_at).toLocaleString()
      : "Time unavailable",
    error: receipt.error,
    receipt: output,
    job_id: typeof output.job_id === "string" ? output.job_id : undefined,
  };
}
