import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, type ListingEvidence, type SearchReview } from "@/lib/api";

export function ListingEvidencePanel({
  jobId,
  evidence,
  review,
}: {
  jobId: string;
  evidence?: ListingEvidence | null;
  review?: SearchReview | null;
}) {
  const client = useQueryClient();
  const [country, setCountry] = useState(evidence?.geographic_eligibility.country ?? "");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const refresh = async () => {
    setPending(true);
    setError(null);
    try {
      await api.refreshJob(jobId, country || undefined);
      await client.invalidateQueries({ queryKey: ["workspace-detail"] });
      await client.invalidateQueries({ queryKey: ["jobs"] });
    } catch {
      setError(
        "Listing details could not be refreshed. Saved evidence may be out of date.",
      );
    } finally {
      setPending(false);
    }
  };
  return (
    <section
      aria-label="Listing verification"
      className="space-y-2 rounded-lg border border-border p-3 text-sm"
    >
      <h3 className="font-semibold">Listing verification</h3>
      <label>
        Eligibility country
        <select
          className="ml-2 rounded border border-border bg-canvas p-1"
          value={country}
          onChange={(event) => setCountry(event.target.value)}
        >
          <option value="">Not specified</option>
          <option value="EG">Egypt</option>
          <option value="DE">Germany</option>
          <option value="US">United States</option>
          {country && !["EG", "DE", "US"].includes(country) ? (
            <option value={country}>{country}</option>
          ) : null}
        </select>
      </label>
      <button
        className="ml-2 rounded border border-border px-2 py-1"
        disabled={pending}
        onClick={() => void refresh()}
      >
        {pending ? "Refreshing listing…" : "Refresh listing evidence"}
      </button>
      {error ? <p role="alert">{error}</p> : null}
      {review ? (
        <div>
          <p>Query match order · Personal fit: {review.checks.fit}</p>
          <ul>
            {review.ranking.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
          <p>Salary check: {review.checks.salary.replaceAll("_", " ").toLowerCase()}</p>
          <p>Application availability: {review.checks.application_availability}</p>
          {review.excluded_reasons.length ? (
            <p>Excluded: {review.excluded_reasons.join(", ")}</p>
          ) : null}
        </div>
      ) : null}
      {evidence ? (
        <>
          {evidence.content_changed ? (
            <p>
              Listing text changed. Any earlier fit analysis or application plan needs
              review.
            </p>
          ) : null}
          <p>
            Detail check: {evidence.status} ·{" "}
            {new Date(evidence.checked_at).toLocaleString()}
          </p>
          <p>
            Geographic hiring: {evidence.geographic_eligibility.state} ·{" "}
            {evidence.geographic_eligibility.country ?? "Country not specified"}
          </p>
          <p>{evidence.geographic_eligibility.reason}</p>
          {evidence.remote_eligibility ? (
            <p>
              Residence evidence: {evidence.remote_eligibility.status} · Source:{" "}
              {evidence.remote_eligibility.source_name} · Vocabulary:{" "}
              {evidence.remote_eligibility.group_version}
            </p>
          ) : null}
          {evidence.geographic_eligibility.excerpt ? (
            <blockquote className="border-l-2 border-border pl-2">
              {evidence.geographic_eligibility.excerpt}
            </blockquote>
          ) : null}
          <p>
            Work authorization: unknown. Geographic hiring evidence does not establish
            personal work authorization.
          </p>
          <p>
            Salary: {evidence.salary.kind} · Gross/net basis:{" "}
            {evidence.salary.gross_net_basis}
          </p>
        </>
      ) : (
        <p>Details and geographic eligibility have not been verified.</p>
      )}
    </section>
  );
}
