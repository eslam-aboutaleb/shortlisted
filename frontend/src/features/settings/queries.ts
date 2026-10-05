/**
 * The settings feature's query hooks (spec §56).
 *
 * The read is the shared shape; the write is here because it carries
 * the optimistic-concurrency rule, which is a property of the
 * settings document and not of a list:
 *
 *  - every write carries the `version` it was read at, because the
 *    backend refuses a write based on a version that has moved on;
 *  - a `409` is retried exactly **once**, against a freshly read
 *    document. One retry is what optimistic concurrency means here; a
 *    second conflict is a real conflict between two writers, and
 *    retrying again would silently discard one of them;
 *  - anything else is the backend's answer and is handed to the caller
 *    untouched, because a refusal's reason is the whole value of it.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, type SettingsPayload, type SettingsResponse } from "@/lib/api";

export const settingsKeys = {
  read: ["settings"] as const,
};

const RESOURCE_STALE_MS = 30_000;

export function useSettings() {
  return useQuery({
    queryKey: settingsKeys.read,
    queryFn: () => api.getSettings(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/**
 * Save the whole preferences document.
 *
 * `mutationFn` takes the document as read, so the version travels
 * with the values it belongs to: a save that re-read the version
 * separately from the values could send values from one read against
 * another's version.
 */
export function useSaveSettings() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (payload: SettingsPayload): Promise<SettingsResponse> => {
      try {
        return await api.patchSettings(payload);
      } catch (error) {
        if (!isConflict(error)) throw error;
        // Optimistic concurrency: the stored preferences moved since
        // this document was read. Re-read once and retry against the
        // version that read reported, carrying the candidate's values
        // over. A second conflict propagates.
        const fresh = await api.getSettings();
        return api.patchSettings({ ...payload, version: fresh.version });
      }
    },
    onSuccess: (saved) => {
      // The stored document is now the response, including its new
      // version, so the form does not keep editing a version that no
      // longer exists.
      client.setQueryData(settingsKeys.read, saved);
    },
  });
}

/** Whether a failure is the version conflict the retry exists for. */
export function isConflict(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    (error as { status?: unknown }).status === 409
  );
}
