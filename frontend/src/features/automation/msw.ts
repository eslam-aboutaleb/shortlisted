/**
 * MSW handlers and fixtures for automation (Plan 42).
 */

import { http, HttpResponse } from "msw";
import type {
  AutomationPolicy,
  BatchRun,
  BatchRunItem,
  PolicyPreviewResponse,
} from "@/lib/api";

export const samplePolicy: AutomationPolicy = {
  id: "policy-test-1",
  candidate_id: "candidate-1",
  mode: "REVIEW_EACH",
  roles: ["Software Engineer", "Backend Developer"],
  locations: ["Remote", "London"],
  seniority_levels: ["Senior"],
  remote_types: ["REMOTE"],
  source_allowlist: ["greenhouse", "lever"],
  excluded_domains: ["spam.com"],
  excluded_companies: ["BadCorp"],
  min_fit_score: 0.75,
  salary_unknown_policy: "REQUIRE_SALARY",
  max_apps_per_run: 5,
  max_apps_per_day: 15,
  max_apps_per_week: 50,
  max_apps_per_employer: 2,
  schedule: "0 9 * * 1-5",
  is_recurring_submit: false,
  policy_version: 1,
  confirmed_at: "2026-10-17T10:00:00Z",
  is_paused: false,
  revoked_at: null,
  is_active: true,
  allows_auto_submit: false,
  created_at: "2026-10-17T10:00:00Z",
};

export const sampleBatch: BatchRun = {
  id: "batch-run-123",
  candidate_id: "candidate-1",
  mode: "REVIEW_EACH",
  status: "RUNNING",
  total: 5,
  succeeded: 2,
  failed: 0,
  skipped: 1,
  uncertain: 0,
  created_at: "2026-10-17T11:00:00Z",
  started_at: "2026-10-17T11:00:05Z",
  finished_at: null,
};

export const sampleBatchItems: BatchRunItem[] = [
  {
    id: "item-1",
    batch_run_id: "batch-run-123",
    candidate_id: "candidate-1",
    job_id: "job-1",
    application_id: "app-1",
    status: "SUCCEEDED",
    attempt: 1,
    policy_version: 1,
    error_detail: null,
    created_at: "2026-10-17T11:00:10Z",
  },
  {
    id: "item-2",
    batch_run_id: "batch-run-123",
    candidate_id: "candidate-1",
    job_id: "job-2",
    application_id: null,
    status: "SKIPPED",
    attempt: 1,
    policy_version: 1,
    error_detail: "Domain not on allowlist",
    created_at: "2026-10-17T11:00:15Z",
  },
];

export const samplePreview: PolicyPreviewResponse = {
  mode: "REVIEW_EACH",
  filters_summary: "Roles: Software Engineer; Min fit: 75%; Remote only",
  sample_matching_roles: ["Senior Backend Engineer", "Lead Python Developer"],
  estimated_daily_budget: 15,
  requires_recurring_consent: false,
};

export interface AutomationMswOptions {
  policy?: AutomationPolicy | null;
  batches?: BatchRun[];
  items?: BatchRunItem[];
  preview?: PolicyPreviewResponse;
}

export function automationHandlers(options: AutomationMswOptions = {}) {
  let policy = options.policy !== undefined ? options.policy : samplePolicy;
  let batches = options.batches ?? [sampleBatch];
  const items = options.items ?? sampleBatchItems;
  const preview = options.preview ?? samplePreview;

  return [
    http.get("/api/automation/policy", () => {
      if (!policy) {
        return HttpResponse.json(
          {
            type: "https://httpstatuses.com/404",
            title: "Not Found",
            status: 404,
            detail: "No automation policy found",
          },
          { status: 404 },
        );
      }
      return HttpResponse.json(policy);
    }),

    http.post("/api/automation/policy", async ({ request }) => {
      const body = (await request.json()) as Partial<AutomationPolicy>;
      policy = {
        ...samplePolicy,
        ...body,
        id: "policy-new",
        is_active: true,
        allows_auto_submit: body.mode === "AUTO_APPLY_ELIGIBLE",
        created_at: new Date().toISOString(),
      };
      return HttpResponse.json(policy);
    }),

    http.post("/api/automation/policy/preview", () => {
      return HttpResponse.json(preview);
    }),

    http.post("/api/automation/policy/pause", () => {
      if (policy) {
        policy = { ...policy, is_paused: true };
      }
      return HttpResponse.json({ status: "paused" });
    }),

    http.post("/api/automation/policy/revoke", () => {
      if (policy) {
        policy = {
          ...policy,
          is_active: false,
          revoked_at: new Date().toISOString(),
        };
      }
      return HttpResponse.json({ status: "revoked" });
    }),

    http.get("/api/automation/batches", () => {
      return HttpResponse.json({ items: batches });
    }),

    http.get("/api/automation/batches/:id", ({ params }) => {
      const batch = batches.find((b) => b.id === params.id) ?? sampleBatch;
      return HttpResponse.json(batch);
    }),

    http.get("/api/automation/batches/:id/items", () => {
      return HttpResponse.json({ items });
    }),

    http.post("/api/automation/batches", async ({ request }) => {
      const body = (await request.json()) as {
        job_ids: string[];
        idempotency_key: string;
        mode: BatchRun["mode"];
      };
      const newBatch: BatchRun = {
        id: `batch-${Date.now()}`,
        candidate_id: "candidate-1",
        mode: body.mode,
        status: "QUEUED",
        total: body.job_ids.length,
        succeeded: 0,
        failed: 0,
        skipped: 0,
        uncertain: 0,
        created_at: new Date().toISOString(),
        started_at: null,
        finished_at: null,
      };
      batches = [newBatch, ...batches];
      return HttpResponse.json(newBatch, { status: 201 });
    }),

    http.post("/api/automation/batches/:id/pause", ({ params }) => {
      batches = batches.map((b) => (b.id === params.id ? { ...b, status: "PAUSED" } : b));
      return HttpResponse.json({ status: "paused" });
    }),

    http.post("/api/automation/batches/:id/cancel", ({ params }) => {
      batches = batches.map((b) =>
        b.id === params.id ? { ...b, status: "CANCELLED" } : b,
      );
      return HttpResponse.json({ status: "cancelled" });
    }),

    http.post("/api/automation/batches/:id/resume", ({ params }) => {
      batches = batches.map((b) =>
        b.id === params.id ? { ...b, status: "RUNNING" } : b,
      );
      return HttpResponse.json({ status: "resumed" });
    }),
  ];
}
