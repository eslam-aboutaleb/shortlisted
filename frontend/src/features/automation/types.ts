import type {
  AutoApplyMode,
  AutomationPolicy,
  AutomationPolicyCreate,
  BatchRun,
  BatchRunItem,
  PolicyPreviewResponse,
} from "@/lib/api";

export type {
  AutoApplyMode,
  AutomationPolicy,
  AutomationPolicyCreate,
  BatchRun,
  BatchRunItem,
  PolicyPreviewResponse,
};

export const AUTO_APPLY_MODE_LABELS: Record<AutoApplyMode, string> = {
  DISCOVER_ONLY: "Discover only",
  PREPARE_ONLY: "Prepare automatically",
  REVIEW_EACH: "Review each (safe default)",
  BATCH_CONFIRMED: "Batch-confirmed",
  AUTO_APPLY_ELIGIBLE: "Auto-apply eligible jobs",
};

export const AUTO_APPLY_MODE_DESCRIPTIONS: Record<AutoApplyMode, string> = {
  DISCOVER_ONLY:
    "Search and rank roles on schedule. Never builds or submits an application.",
  PREPARE_ONLY:
    "Build reviewable application packets automatically. Never submits to employers.",
  REVIEW_EACH:
    "Prepare packets, then pause and require approval per job before submitting.",
  BATCH_CONFIRMED:
    "Prepare all jobs in a batch, requiring one explicit approval for the entire set.",
  AUTO_APPLY_ELIGIBLE:
    "Submit eligible applications unattended when all deterministic safety gates pass.",
};

export const BATCH_STATUS_LABELS: Record<string, string> = {
  QUEUED: "Queued",
  RUNNING: "Running",
  PAUSED: "Paused",
  COMPLETED: "Completed",
  PARTIALLY_COMPLETED: "Partially completed",
  CANCELLED: "Cancelled",
  NEEDS_ATTENTION: "Needs attention",
  FAILED: "Failed",
};
