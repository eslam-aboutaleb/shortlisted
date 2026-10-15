/**
 * Whether the candidate's search setup is finished, and what is left of it.
 *
 * The dashboard and the shell need the same answer to the same question,
 * and both need it the same way: onboarding is the product's first run, so
 * a candidate who has not finished it must be *offered* the rest of it and
 * never blocked by it. The rule is therefore stated once, here, and read
 * through one cached query by both, rather than each of them guessing from
 * a different endpoint.
 *
 * **The rule**, from the two endpoints the product already has:
 *
 *  - *A profile must exist.* `GET /api/profile` answers `404` with
 *    `code: "profile"` when nothing has been extracted yet, which is the
 *    backend's own statement that no CV has been uploaded.
 *  - *The preferences must name at least one target role.*
 *    `SearchPreferences.expand()` builds the discovery matrix out of
 *    `included_roles`, and with no roles the matrix is empty: a run that
 *    cannot return anything is not a run the candidate chose.
 *
 * Everything else the wizard collects is optional by the backend's own
 * validation, so none of it makes setup unfinished: no locations means a
 * search runs everywhere (`app/application/job/search_matrix.py`), no
 * salary floor keeps postings that never stated a pay, and no technologies
 * keeps postings that never named one. A candidate who deliberately left
 * those open has finished setup.
 *
 * **A read that failed is not a claim.** A profile the API could not
 * answer, or preferences that errored, leaves the state `unknown`: the
 * panel disappears and the shell still offers the setup route, but nothing
 * on screen says setup is unfinished, because nobody checked. The same
 * `unknown` covers the read still being in flight, so no caller has to
 * reason about two kinds of "not yet".
 */

import { useQuery } from "@tanstack/react-query";

import { ApiProblem, api } from "@/lib/api";

/** The wizard step that uploads the CV, named as the wizard names it. */
export const CV_STEP = { step: 1, label: "Upload your CV" } as const;

/** The wizard step that names the roles to search for. */
export const ROLES_STEP = { step: 2, label: "Target roles" } as const;

/** One step the candidate still has to take, in wizard order. */
export interface SetupStep {
  readonly step: number;
  readonly label: string;
}

export interface SetupStatus {
  readonly state: "incomplete" | "complete" | "unknown";
  /** The steps still undone, in the order the wizard asks for them. */
  readonly remaining: readonly SetupStep[];
}

/** The read has not answered, or could not: an unknown is never a claim. */
export const UNKNOWN_SETUP: SetupStatus = { state: "unknown", remaining: [] };

/** The one cached answer the shell and the dashboard share. */
export const SETUP_STATUS_KEY = ["setup-status"] as const;

/**
 * Whether the candidate is on the wizard's own route.
 *
 * The shell stays out of the wizard: inside it, the step indicator is the
 * navigation, and the wizard polls `/api/profile` itself while it extracts
 * a CV. A shell reading of the same endpoints is a second, racier reader
 * of state the wizard is in the middle of changing, so on those routes
 * this state is neither read nor shown.
 */
export function isOnboardingRoute(pathname: string): boolean {
  return pathname.startsWith("/onboarding");
}

/**
 * The extracted profile, `null` when there is none, `undefined` when the
 * read failed and nothing can be concluded from it.
 *
 * A `404` with `code: "profile"` is the backend saying there is no
 * profile; anything else - a 500, a dropped connection - is the API
 * failing to answer, which is a different fact and must not be read as
 * "the candidate never uploaded a CV".
 */
async function readProfile() {
  try {
    return await api.getProfile();
  } catch (error) {
    return error instanceof ApiProblem && error.code === "profile" ? null : undefined;
  }
}

async function readSetupStatus(): Promise<SetupStatus> {
  const profile = await readProfile();
  if (profile === undefined) return UNKNOWN_SETUP;

  const settings = await api.getSettings().catch(() => null);
  if (settings === null) return UNKNOWN_SETUP;

  const remaining: SetupStep[] = [];
  if (profile === null) remaining.push(CV_STEP);
  if (settings.included_roles.length === 0) remaining.push(ROLES_STEP);

  return remaining.length === 0
    ? { state: "complete", remaining: [] }
    : { state: "incomplete", remaining };
}

/**
 * The setup state, read once and shared.
 *
 * `retry: false` is deliberate: the failure this has to survive is a
 * stopped API, and three retried reads of two endpoints is exactly the
 * noise that failure does not need. The answer is cached for the same
 * thirty seconds the page's other reads use, so walking the navigation
 * does not re-read anything.
 */
export function useSetupStatus(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: SETUP_STATUS_KEY,
    queryFn: readSetupStatus,
    staleTime: 30_000,
    retry: false,
    enabled: options.enabled,
  });
}

/**
 * The step the shell's setup entry opens.
 *
 * The wizard's first step while setup is unfinished, because that is where
 * the wizard starts and every missing step is reached from it by walking
 * forward; the roles step once setup is finished, because "edit search
 * setup" is a question about what to search for and that is where the
 * wizard answers it.
 */
export function setupEntryStep(status: SetupStatus): number {
  return status.state === "incomplete" ? CV_STEP.step : ROLES_STEP.step;
}
