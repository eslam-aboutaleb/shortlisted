/**
 * The instant stop: `GET`/`PATCH /api/settings/system`.
 *
 * The two reads and writes live in their own module, not inside
 * `SettingsPage`, because two pages need them: the settings page owns
 * the switch, and the dashboard shows the banner the switch explains.
 * A page module that another page imports is a page module the router
 * cannot split - the dashboard's chunk would carry the whole settings
 * form, and the initial bundle would grow by a page nobody has opened.
 *
 * Nothing about the stop is a preference-document field, which is why
 * it is not entered through `useSaveSettings` - the toggle is not
 * saved, it is switched, and a save would conflate the two.
 */

import { ApiProblem, NetworkError, type ProblemBody } from "@/lib/api";
import { API_BASE, jsonHeaders } from "@/lib/api";

/**
 * The live stop state, as `GET /api/settings/system` reports it.
 *
 * `stopped` is the one answer the switch cares about, and `trigger` says
 * which switch is responsible: `"stop_file"` is the deployment's own file
 * and `"settings"` is the settings page's toggle. They are named apart
 * because turning that switch off cannot remove someone else's file.
 */
export interface SystemStopState {
  stopped: boolean;
  trigger: string | null;
  stop_file: string;
  stop_state_file: string;
}

/** Read the stop state as the deployment currently holds it. */
export async function readSystemStop(): Promise<SystemStopState> {
  return stopRequest(`${API_BASE}/settings/system`);
}

/** Switch the stop on or off, and read back what was stored. */
export async function writeSystemStop(stopped: boolean): Promise<SystemStopState> {
  return stopRequest(`${API_BASE}/settings/system`, {
    method: "PATCH",
    body: JSON.stringify({ stopped }),
  });
}

async function stopRequest(path: string, init?: RequestInit): Promise<SystemStopState> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers: jsonHeaders(undefined, init) });
  } catch (cause) {
    throw new NetworkError(undefined, { cause });
  }
  if (!response.ok) throw new ApiProblem((await response.json()) as ProblemBody);
  return (await response.json()) as SystemStopState;
}
