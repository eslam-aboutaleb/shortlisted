import type { Page } from "@playwright/test";
import type { AnswerPayload, PausePayload, StartResponse } from "../../src/lib/api";
import {
  applicationDetail,
  field,
  job,
  plan,
  PROFILE,
  RESUMES,
  CAREER_FACTS,
} from "../../src/features/applications/msw";

/** Stateful HTTP boundary for browser UX journeys. Real engine/ATS and SQL
 * invariants run separately in tests/browser and tests/integration. */
export async function applicationJourney(
  page: Page,
  options: {
    pause?: "UNKNOWN_QUESTION" | "OTP_REQUIRED";
    onFill?: () => Promise<void>;
    onSurface?: () => Promise<void>;
    onResume?: () => Promise<void>;
    onSubmit?: () => Promise<void>;
  } = {},
) {
  const selected = job({ status: "SCORED", company: "IncludedCo" });
  const low = job({
    id: "low-pay",
    title: "Backend low salary",
    company: "IncludedCo",
    salary: null,
  });
  if (selected.salary) {
    low.salary = structuredClone(selected.salary);
    low.salary.original.min = { amount: "100", currency: "EGP" };
    low.salary.original.max = { amount: "200", currency: "EGP" };
  }
  const fields = [
    field({
      field_id: "full_name",
      label: "Full name",
      answer: PROFILE.full_name,
      origin: "PROFILE",
      confidence: 1,
      category: "identity",
    }),
    field({
      field_id: "resume",
      label: "Resume",
      kind: "FILE",
      resume_id: "resume-1",
      origin: "PROFILE",
      confidence: 1,
    }),
    field({
      field_id: "why",
      label: "Why this role",
      answer: "Verified Python experience",
      origin: "CV_FACT",
      evidence_ids: ["fact-python"],
      confidence: 1,
    }),
  ];
  if (options.pause === "UNKNOWN_QUESTION")
    fields.push(
      field({
        field_id: "notice",
        label: "Notice period at your current employer",
        category: "unknown",
      }),
    );
  const detail: StartResponse = applicationDetail({
    plan: plan({
      job_id: "job-1",
      resume_id: "resume-1",
      mode: "REVIEW_AND_SUBMIT",
      fields,
    }),
    fields_filled: [],
    steps_filled: [],
  });
  const state = {
    detail,
    answers: [] as AnswerPayload[],
    prepared: false,
    submitted: 0,
    excluded: [] as string[],
    requests: [] as {
      method: string;
      path: string;
      body: Record<string, unknown> | null;
    }[],
    previewVersion: 0,
    authorizedVersion: -1,
  };
  if (options.pause) {
    detail.status = "NEEDS_USER_INPUT";
    detail.pause = {
      kind: "USER_INPUT",
      reason: options.pause,
      prompt:
        options.pause === "UNKNOWN_QUESTION"
          ? "Answer your employer's notice-period question."
          : "Enter the employer's verification code in the browser.",
      resume_token: "fixture-resume-token",
      step_index: 0,
      url: "http://127.0.0.1:8931/fields/otp",
      context: { field_ids: ["notice"] },
    } satisfies PausePayload;
  }
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    const body = request.postDataJSON() as Record<string, unknown> | null;
    if (method !== "GET") state.requests.push({ method, path, body });
    const json = (data: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: "application/json",
        body: JSON.stringify(data),
      });
    if (path === "/api/auth/session")
      return json({
        mode: "local_single_user",
        required: false,
        authenticated: true,
        candidate_id: "journey-fixture",
        display_name: "Synthetic Applicant",
      });
    if (path === "/api/health/ready")
      return json({
        status: "ready",
        dependencies: [],
        checked_at: "2026-10-26T00:00:00Z",
      });
    if (path === "/api/profile") return json(PROFILE);
    if (path === "/api/profile/facts") return json(CAREER_FACTS);
    if (path === "/api/resumes") return json(RESUMES);
    if (path === "/api/jobs") {
      const jobs = [
        selected,
        low,
        job({ id: "excluded", title: "Excluded role", company: "ExcludedCo" }),
      ]
        .filter((item) => !state.excluded.includes(item.company))
        // Scripted salary response; financial policy is exercised against SQL in acceptance tests.
        .filter(
          (item) => !url.searchParams.has("salary_amount") || item.id !== "low-pay",
        );
      return json({ items: jobs, has_more: false, next_cursor: null });
    }
    if (path === "/api/jobs/job-1") return json(selected);
    if (path === "/api/applications/prepare") {
      state.prepared = true;
      detail.mode = typeof body?.mode === "string" ? body.mode : "PREPARE_ONLY";
      detail.plan.mode = detail.mode;
      return json(detail, 201);
    }
    if (path === "/api/applications/app-1/start") {
      await options.onFill?.();
      detail.fields_filled = ["full_name", "resume", "why"];
      detail.steps_filled = [0];
      return json(detail);
    }
    if (path === "/api/applications/app-1/pause") {
      await options.onSurface?.();
      return json(detail.pause);
    }
    if (path === "/api/applications/app-1/resume") {
      await options.onResume?.();
      const answers = (body?.answers ?? {}) as Record<string, string>;
      for (const [id, value] of Object.entries(answers)) {
        const target = detail.plan.fields.find((item) => item.field_id === id);
        if (target) {
          target.answer = value;
          target.origin = "USER_PROVIDED";
        }
      }
      detail.pause = null;
      detail.status = "READY_FOR_REVIEW";
      state.previewVersion++;
      return json(detail);
    }
    if (path === "/api/applications/app-1/answers" && method === "GET")
      return json({ application_id: "app-1", answers: state.answers });
    if (path.startsWith("/api/applications/app-1/answers/") && method === "PATCH") {
      const id = path.split("/").pop();
      const target = detail.plan.fields.find((item) => item.field_id === id);
      if (target) {
        target.answer = typeof body?.value === "string" ? body.value : "";
        target.origin = "USER_PROVIDED";
      }
      const saved = {
        id: id!,
        field_id: id!,
        question_text: target?.label ?? "Answer",
        category: target?.category ?? "identity",
        value: typeof body?.value === "string" ? body.value : "",
        origin: "MANUAL",
        needs_user_input: false,
        edited_by_user: true,
      };
      state.answers = [...state.answers.filter((item) => item.id !== id), saved];
      state.previewVersion++;
      return json(saved);
    }
    if (path === "/api/applications/app-1/submission-preview")
      return json({
        preview_token: `preview:${state.previewVersion}`,
        snapshot: {
          application_id: "app-1",
          employer: selected.company,
          recipient: selected.apply_url,
          posting_url: selected.url,
          resume_id: "resume-1",
          resume_hash: "hash-original",
          resume_label: "Original CV",
          attachments: ["resume-1"],
          fields: detail.plan.fields,
          observed_fields: [],
        },
      });
    if (path === "/api/applications/app-1/approve") {
      if (body?.preview_token !== `preview:${state.previewVersion}`)
        return json(
          { code: "needs_user_action", detail: "Review the changed preview." },
          409,
        );
      state.authorizedVersion = state.previewVersion;
      return json({
        application_id: "app-1",
        approved: true,
        eeo_legal: body.eeo_legal,
        authorization_id: `authorization:${state.previewVersion}`,
      });
    }
    if (path === "/api/applications/app-1/submit") {
      if (
        body?.authorization_id !== `authorization:${state.previewVersion}` ||
        state.authorizedVersion !== state.previewVersion
      )
        return json(
          { code: "needs_user_action", detail: "A scoped authorization is required." },
          409,
        );
      const duplicate = state.submitted > 0;
      if (!duplicate) {
        await options.onSubmit?.();
        state.submitted++;
      }
      detail.status = "SUBMITTED";
      return json({
        application_id: "app-1",
        status: "SUBMITTED",
        submitted: true,
        duplicate,
        confirmation: {
          url: "http://127.0.0.1:8931/done",
          captured_at: "2026-10-26T00:00:00Z",
          text: "Application received",
          screenshot: "fixture-receipt",
        },
      });
    }
    if (path === "/api/applications/app-1") return json(detail);
    if (path === "/api/applications")
      return json({
        items: state.prepared
          ? [
              {
                id: "app-1",
                job_id: "job-1",
                status: detail.status,
                mode: detail.mode,
                attempt: 1,
                created_at: "2026-10-26T00:00:00Z",
                updated_at: "2026-10-26T00:00:00Z",
                blocked_reason: null,
              },
            ]
          : [],
        has_more: false,
        next_cursor: null,
      });
    return route.fallback();
  });
  return state;
}
