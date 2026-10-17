/**
 * Types for the conversation-first Agent Workspace (Issue #3).
 */

export interface SalaryTrack {
  amount?: number | null;
  currency: string;
  period: "YEARLY" | "MONTHLY" | "HOURLY";
  type: "gross" | "net" | "unspecified";
}

export interface HardSalaryFloor {
  amount: number;
  currency: string;
  period: "YEARLY" | "MONTHLY" | "HOURLY";
}

export interface CampaignBriefData {
  roles: string[];
  seniority_levels: string[];
  locations: string[];
  remote_scope: string;
  local_salary: SalaryTrack;
  intl_salary: SalaryTrack;
  hard_salary_floor?: HardSalaryFloor | null;
  excluded_companies: string[];
  selected_cv_id?: string | null;
  selected_cv_label?: string | null;
  mode: "PREPARE_ONLY" | "REVIEW_EACH" | "BATCH_CONFIRMED" | "AUTO_APPLY_ELIGIBLE";
  daily_budget: number;
  weekly_budget: number;
  authorization_scope: string;
  authorization_expires_at?: string | null;
}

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

export type InterventionKind =
  | "missing_answer"
  | "captcha_mfa_login"
  | "upload_failure"
  | "provider_rejection"
  | "unsupported_site";

export interface InterventionData {
  id: string;
  job_id: string;
  job_title: string;
  company: string;
  application_id?: string;
  kind: InterventionKind;
  description: string;
  question_text?: string;
  field_id?: string;
  field_type?: string;
  options?: string[];
  resolved: boolean;
}

export type DrawerTarget =
  | { type: "job"; jobId: string }
  | { type: "application"; applicationId: string }
  | { type: "browser"; applicationId: string }
  | { type: "capabilities" }
  | null;
