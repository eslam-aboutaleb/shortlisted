/**
 * MSW fixtures and handlers for the settings feature (spec §56).
 *
 * The settings handlers are stateful rather than static: a save has
 * to be visible to the next read, or a test that edits a preference
 * and reads it back would be asserting against the fixture instead of
 * against the round trip.
 */

import { http, HttpResponse } from "msw";

import type { SettingsPayload, SettingsResponse } from "@/lib/api";
import { problem } from "@/test/handlers";

export { problem };

/** The stored preferences a candidate arrives with. */
export function settings(overrides: Partial<SettingsResponse> = {}): SettingsResponse {
  return {
    version: 4,
    included_roles: ["Backend Engineer"],
    excluded_roles: [],
    role_aliases: { "backend developer": "Backend Engineer" },
    locations: ["Cairo"],
    remote_scope: "country",
    employment_types: ["full_time"],
    seniority_levels: ["SENIOR"],
    min_experience_years: 3,
    salary_floors: { "EGP/MONTH": 40000 },
    require_disclosed_salary: false,
    excluded_companies: { names: [], mode: "substring" },
    preferred_companies: { names: [], mode: "substring" },
    max_age_days: 14,
    complexity_ceiling: "complex",
    technologies: ["Python"],
    languages: ["English"],
    industries: [],
    limits: { discover: 50, shortlist: 25, prepare: 10, submit: 5, overfetch_factor: 1 },
    ...overrides,
  };
}

export interface SettingsHandlerOptions {
  /** The document every `GET` answers with, unless a test overrides it. */
  readonly settings?: SettingsResponse;
  /** Recorded `PATCH` bodies, one per attempt. */
  readonly patches?: Array<SettingsPayload>;
  /** The version the next successful write stores. */
  readonly nextVersion?: number;
}

/** Handlers for the settings endpoints. */
export function settingsHandlers(options: SettingsHandlerOptions = {}) {
  const nextVersion = options.nextVersion ?? 5;
  return [
    http.get("/api/settings", () => HttpResponse.json(options.settings ?? settings())),
    http.patch("/api/settings", async ({ request }) => {
      const body = (await request.json()) as SettingsPayload;
      options.patches?.push(body);
      return HttpResponse.json({ ...settings(), ...body, version: nextVersion });
    }),
  ];
}
