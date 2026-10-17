/** Read-only publisher; mutations remain unavailable until shared runtime controls ship. */
import type { QueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { WebMcpToolDefinition } from "./types";
export interface WebMcpToolOptions {
  queryClient?: QueryClient;
  enableMutations?: boolean;
}
export function createApplicationWebMcpTools(
  _options: WebMcpToolOptions = {},
): WebMcpToolDefinition[] {
  return [
    {
      name: "list_application_statuses",
      description: "Read the current account's application ledger. Does not start work.",
      inputSchema: { type: "object", properties: {}, additionalProperties: false },
      execute: async () => {
        const result = await api.listApplications({ limit: "20" });
        return {
          items: result.items.map((item) => ({
            application_id: item.id,
            job_id: item.job_id,
            status: item.status,
            mode: item.mode,
            updated_at: item.updated_at,
          })),
        };
      },
    },
    {
      name: "inspect_application",
      description:
        "Read an owned application's actual status and review link; does not submit or approve.",
      inputSchema: {
        type: "object",
        properties: { application_id: { type: "string", minLength: 1, maxLength: 128 } },
        required: ["application_id"],
        additionalProperties: false,
      },
      execute: async (input) => {
        if (
          typeof input.application_id !== "string" ||
          !input.application_id ||
          input.application_id.length > 128 ||
          Object.keys(input).some((key) => key !== "application_id")
        )
          throw new Error("Invalid application ID");
        const app = await api.getApplication(input.application_id);
        return {
          application_id: app.application_id,
          status: app.status,
          mode: app.mode,
          review_url: `/applications/${encodeURIComponent(app.application_id)}/review`,
        };
      },
    },
  ];
}
