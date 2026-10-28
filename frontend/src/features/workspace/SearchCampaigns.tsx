import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type SearchCampaign } from "@/lib/api";
import { assistantConversationStorageKey } from "@/features/assistant/conversations";

export function SearchCampaigns({
  onSearch,
  busy,
}: {
  onSearch: (campaign: SearchCampaign) => void;
  busy: boolean;
}) {
  const client = useQueryClient();
  const scope = assistantConversationStorageKey();
  const key = ["search-campaigns", scope];
  const campaigns = useQuery({ queryKey: key, queryFn: api.listSearchCampaigns });
  const [query, setQuery] = useState("");
  const [country, setCountry] = useState("");
  const [remoteOnly, setRemoteOnly] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    if (!query.trim() || pending) return;
    setPending(true);
    setError(null);
    try {
      await api.createSearchCampaign(query.trim(), country || undefined, remoteOnly);
      setQuery("");
      await client.invalidateQueries({ queryKey: key });
    } catch {
      setError(
        "The campaign could not be saved. Check the search connection and try again.",
      );
    } finally {
      setPending(false);
    }
  };
  const change = async (campaign: SearchCampaign, status: SearchCampaign["status"]) => {
    setPending(true);
    setError(null);
    try {
      await api.changeSearchCampaign(campaign, status);
      await client.invalidateQueries({ queryKey: key });
    } catch {
      setError(
        "The campaign could not be changed. Refresh its saved state before retrying.",
      );
      await campaigns.refetch();
    } finally {
      setPending(false);
    }
  };

  return (
    <section
      aria-label="Saved search campaigns"
      className="border-b border-border p-4 text-sm"
    >
      <details>
        <summary className="cursor-pointer font-semibold">Saved search campaigns</summary>
        <p className="my-2 text-xs text-secondary">
          Campaigns save a snapshot of search preferences. Applications require review.
          Pausing stops the next campaign search; an in-flight search may finish.
        </p>
        <form
          className="my-3 flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <label className="min-w-0 flex-1">
            Role keywords
            <input
              className="mt-1 block w-full rounded border border-border bg-canvas p-2"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              required
              maxLength={300}
              placeholder="Python engineer"
            />
          </label>
          <label>
            Eligibility country
            <select
              value={country}
              onChange={(event) => setCountry(event.target.value)}
              className="mt-1 block rounded border border-border bg-canvas p-2"
            >
              <option value="">Not specified</option>
              <option value="EG">Egypt</option>
            </select>
          </label>
          <button
            className="rounded border border-border px-3 py-2"
            disabled={pending || !query.trim()}
          >
            Save campaign
          </button>
          <label className="flex items-center gap-2 p-2">
            <input
              type="checkbox"
              checked={remoteOnly}
              onChange={(event) => setRemoteOnly(event.target.checked)}
            />
            Remote only
          </label>
        </form>
        {campaigns.isError ? (
          <p role="alert">
            Campaigns unavailable.{" "}
            <button onClick={() => void campaigns.refetch()}>Retry</button>
          </p>
        ) : null}
        {error ? <p role="alert">{error}</p> : null}
        <ul className="max-h-60 space-y-3 overflow-y-auto">
          {campaigns.data?.map((campaign) => (
            <li key={campaign.id} className="rounded border border-border p-3">
              <p className="font-medium">
                {campaign.name} · {campaign.status}
              </p>
              <p className="text-xs text-secondary">
                Sources: {campaign.source_names.join(", ")} · Revision {campaign.revision}
              </p>
              <p className="text-xs">
                Eligibility country: {campaign.eligibility_country ?? "Not specified"}
              </p>
              <p className="text-xs">
                Work arrangement:{" "}
                {campaign.preferences.workplace_types?.join(", ") || "Not specified"}
              </p>
              <p className="text-xs">
                Excluded employers:{" "}
                {campaign.preferences.excluded_companies.names.join(", ") || "None saved"}
              </p>
              {campaign.last_run_key ? (
                <p className="text-xs">A search result is saved for this campaign.</p>
              ) : null}
              {campaign.status !== "CANCELLED" ? (
                <div className="mt-2 flex flex-wrap gap-3">
                  <button
                    disabled={busy || pending || campaign.status !== "ACTIVE"}
                    onClick={() => onSearch(campaign)}
                    aria-label={`Search ${campaign.name}`}
                  >
                    Search campaign
                  </button>
                  <button
                    disabled={busy || pending}
                    onClick={() =>
                      void change(
                        campaign,
                        campaign.status === "ACTIVE" ? "PAUSED" : "ACTIVE",
                      )
                    }
                    aria-label={`${campaign.status === "ACTIVE" ? "Pause" : "Resume"} ${campaign.name}`}
                  >
                    {campaign.status === "ACTIVE" ? "Pause" : "Resume"}
                  </button>
                  <button
                    disabled={busy || pending}
                    onClick={() => void change(campaign, "CANCELLED")}
                    aria-label={`Cancel ${campaign.name}`}
                  >
                    Cancel
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      </details>
    </section>
  );
}
