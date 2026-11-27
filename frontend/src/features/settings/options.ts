/** Dashboard options: `GET`/`PATCH /api/settings/options` (job feeds and MCP scopes). */

import {
  API_BASE,
  ApiProblem,
  NetworkError,
  jsonHeaders,
  type ProblemBody,
} from "@/lib/api";

export interface JobFeedOption {
  name: string;
  enabled: boolean;
}

export interface McpScopeOption {
  scope: string;
  enabled: boolean;
  /** A locked scope cannot be switched on from the dashboard. */
  locked: boolean;
}

export interface DashboardOptions {
  feeds: JobFeedOption[];
  mcp: { enabled: boolean; scopes: McpScopeOption[] };
}

export interface OptionsPatch {
  feeds?: Record<string, boolean>;
  mcp_scopes?: Record<string, boolean>;
}

async function request(init?: RequestInit): Promise<DashboardOptions> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/settings/options`, {
      ...init,
      headers: jsonHeaders(undefined, init),
    });
  } catch (cause) {
    throw new NetworkError(undefined, { cause });
  }
  if (!response.ok) throw new ApiProblem((await response.json()) as ProblemBody);
  return (await response.json()) as DashboardOptions;
}

export const readOptions = (): Promise<DashboardOptions> => request();

export const writeOptions = (patch: OptionsPatch): Promise<DashboardOptions> =>
  request({ method: "PATCH", body: JSON.stringify(patch) });
