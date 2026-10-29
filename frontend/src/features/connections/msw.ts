/**
 * MSW handlers and fixtures for connections center & browser control lease (Plan 43).
 */

import { http, HttpResponse } from "msw";
import type {
  CompatibilityMatrixEntry,
  ConnectionCapability,
  ConnectionTestResult,
  ControlLease,
} from "@/lib/api";

export const sampleCapabilities: ConnectionCapability[] = [
  {
    service_type: "search",
    name: "Web & Job Search Provider",
    status: "connected",
    enabled: true,
    scopes: ["jobs:read", "serp:query"],
    metadata: { engine: "duckduckgo" },
  },
  {
    service_type: "browser",
    name: "Autonomous Browser Worker",
    status: "connected",
    enabled: true,
    scopes: ["browser:control", "dom:inspect"],
    metadata: { engine: "playwright" },
  },
  {
    service_type: "email",
    name: "Email Dispatcher & Monitoring",
    status: "not_configured",
    enabled: false,
    scopes: ["email:send"],
    metadata: {},
  },
  {
    service_type: "cv_parser",
    name: "Resume & Document Parser",
    status: "connected",
    enabled: true,
    scopes: ["doc:parse_pdf"],
    metadata: {},
  },
  {
    service_type: "models",
    name: "Primary LLM Inference Hub",
    status: "connected",
    enabled: true,
    scopes: ["models:generate"],
    metadata: { default_model: "gemini-2.5-flash" },
  },
  {
    service_type: "voice",
    name: "Voice & Speech Interaction",
    status: "not_configured",
    enabled: false,
    scopes: ["voice:synthesize"],
    metadata: {},
  },
  {
    service_type: "brave_search",
    name: "Brave Search MCP Provider",
    status: "connected",
    enabled: true,
    scopes: ["search:web", "jobs:discover"],
    metadata: { transport: "mcp_http", locale: "EG" },
  },
  {
    service_type: "webmcp",
    name: "WebMCP Browser & Employer Bridge",
    status: "connected",
    enabled: true,
    scopes: ["webmcp:inspect", "webmcp:bridge"],
    metadata: { browser_supported: true, employer_tools_detected: 2 },
  },
  {
    service_type: "github",
    name: "GitHub Portfolio MCP (Read-Only)",
    status: "connected",
    enabled: true,
    scopes: ["repo:read", "portfolio:evidence"],
    metadata: { transport: "mcp_http", access: "read_only" },
  },
];

export const sampleMatrix: CompatibilityMatrixEntry[] = [
  {
    ats_name: "Greenhouse",
    direct_fill: true,
    questionnaire_fill: true,
    file_upload: true,
    status_tracking: true,
    notes: "Full multipart and iframe support verified.",
  },
  {
    ats_name: "Lever",
    direct_fill: true,
    questionnaire_fill: true,
    file_upload: true,
    status_tracking: true,
    notes: "Direct file upload supported.",
  },
  {
    ats_name: "Workday",
    direct_fill: true,
    questionnaire_fill: true,
    file_upload: false,
    status_tracking: true,
    notes: "Multi-page application flow supported with mandatory takeover on login.",
  },
];

export const sampleControlLease: ControlLease = {
  session_id: "session-456",
  application_id: "app-123",
  state: "AGENT_EXCLUSIVE",
  intervention_type: "NONE",
  intervention_reason: null,
  taken_over_by: null,
  acquired_at: "2026-10-17T11:00:00Z",
  last_checkpoint_url: "https://boards.greenhouse.io/job/123",
  last_checkpoint_at: "2026-10-17T11:01:00Z",
  checkpoint_verification_status: "VERIFIED",
  metadata: {},
};

export function connectionsHandlers() {
  let capabilities = [...sampleCapabilities];
  let lease = { ...sampleControlLease };

  return [
    http.get("/api/connections/search/providers", () => HttpResponse.json([])),
    http.get("/api/connections", () => {
      return HttpResponse.json(capabilities);
    }),

    http.get("/api/connections/compatibility", () => {
      return HttpResponse.json(sampleMatrix);
    }),

    http.post("/api/connections/:serviceType/test", ({ params }) => {
      const { serviceType } = params;
      const serviceName = typeof serviceType === "string" ? serviceType : "Service";
      const res: ConnectionTestResult = {
        service_type: serviceName,
        status: "connected",
        success: true,
        latency_ms: 45.2,
        message: `${serviceName} preflight check passed. Responsive.`,
      };
      return HttpResponse.json(res);
    }),

    http.post("/api/connections/:serviceType/configure", async ({ params, request }) => {
      const { serviceType } = params;
      const body = (await request.json()) as { enabled?: boolean };
      capabilities = capabilities.map((c) =>
        c.service_type === serviceType
          ? {
              ...c,
              enabled: body.enabled ?? c.enabled,
              status: body.enabled ? "connected" : c.status,
            }
          : c,
      );
      const updated = capabilities.find((c) => c.service_type === serviceType);
      return HttpResponse.json(updated);
    }),

    http.post("/api/connections/:serviceType/disconnect", ({ params }) => {
      const { serviceType } = params;
      capabilities = capabilities.map((c) =>
        c.service_type === serviceType
          ? { ...c, enabled: false, status: "disconnected" as const }
          : c,
      );
      const updated = capabilities.find((c) => c.service_type === serviceType);
      return HttpResponse.json(updated);
    }),

    http.get("/api/applications/:id/browser/lease", () => {
      return HttpResponse.json(lease);
    }),

    http.post("/api/applications/:id/browser/lease/takeover", async ({ request }) => {
      const body = (await request.json()) as { user_id?: string; reason?: string };
      lease = {
        ...lease,
        state: "USER_TAKEOVER",
        taken_over_by: body.user_id || "candidate",
      };
      return HttpResponse.json(lease);
    }),

    http.post("/api/applications/:id/browser/lease/handback", () => {
      lease = {
        ...lease,
        state: "AGENT_EXCLUSIVE",
        taken_over_by: null,
        checkpoint_verification_status: "VERIFIED",
      };
      return HttpResponse.json(lease);
    }),
  ];
}
