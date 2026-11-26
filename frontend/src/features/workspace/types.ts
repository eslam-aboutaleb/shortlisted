/**
 * Types for the conversation-first Agent Workspace (Issue #3).
 */

export type ActivityMilestone =
  | "searching"
  | "eligibility"
  | "preparing"
  | "filling"
  | "waiting_for_input"
  | "submitting"
  | "confirmed";

export type ToolLifecycleStatus =
  "queued" | "running" | "succeeded" | "blocked" | "failed" | "cancelled";

export interface ActivityItem {
  id: string;
  correlation_id: string;
  job_id?: string;
  job_title?: string;
  company?: string;
  milestone: ActivityMilestone;
  status: ToolLifecycleStatus;
  summary: string;
  timestamp: string;
  duration_ms?: number;
  error?: string | null;
  receipt?: Record<string, unknown>;
}

export type DrawerTarget =
  | { type: "job"; jobId: string }
  | { type: "application"; applicationId: string }
  | { type: "browser"; applicationId: string }
  | { type: "capabilities" }
  | null;
