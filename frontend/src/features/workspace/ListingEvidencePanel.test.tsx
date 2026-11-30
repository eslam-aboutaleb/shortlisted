import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import "@/test/render";
import type { ListingEvidence, SearchReview } from "@/lib/api";

import { ListingEvidencePanel } from "./ListingEvidencePanel";

const evidence = {
  status: "VERIFIED",
  checked_at: "2026-10-17T10:00:00Z",
  content_changed: true,
  geographic_eligibility: {
    state: "ELIGIBLE",
    country: "EG",
    reason: "The posting lists Egypt.",
    excerpt: "Open to candidates in Egypt",
  },
  remote_eligibility: {
    status: "MATCH",
    source_name: "the posting",
    group_version: "v3",
  },
  salary: { kind: "RANGE", gross_net_basis: "GROSS" },
} as unknown as ListingEvidence;

const review = {
  checks: { fit: "STRONG", salary: "MEETS_FLOOR", application_availability: "OPEN" },
  ranking: { reasons: ["Title match", "Skills overlap"] },
  excluded_reasons: ["Too senior", "On-site"],
} as unknown as SearchReview;

function mount(props: Parameters<typeof ListingEvidencePanel>[0]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ListingEvidencePanel {...props} />
    </QueryClientProvider>,
  );
}

describe("ListingEvidencePanel", () => {
  it("says details were never verified when there is no evidence", () => {
    mount({ jobId: "j1" });
    expect(
      screen.getByText("Details and geographic eligibility have not been verified."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Work authorization/)).not.toBeInTheDocument();
  });

  it("shows every piece of evidence and never claims work authorization", () => {
    mount({ jobId: "j1", evidence, review });
    expect(screen.getByText(/Listing text changed/)).toBeInTheDocument();
    expect(screen.getByText(/Detail check: VERIFIED/)).toBeInTheDocument();
    expect(screen.getByText(/Geographic hiring: ELIGIBLE · EG/)).toBeInTheDocument();
    expect(screen.getByText("The posting lists Egypt.")).toBeInTheDocument();
    expect(
      screen.getByText(
        /Residence evidence: MATCH · Source: the posting · Vocabulary: v3/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Open to candidates in Egypt")).toBeInTheDocument();
    expect(screen.getByText(/Work authorization: unknown/)).toBeInTheDocument();
    expect(
      screen.getByText(/Salary: RANGE · Gross\/net basis: GROSS/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Personal fit: STRONG/)).toBeInTheDocument();
    expect(screen.getByText("Title match")).toBeInTheDocument();
    expect(screen.getByText("Salary check: meets floor")).toBeInTheDocument();
    expect(screen.getByText("Application availability: OPEN")).toBeInTheDocument();
    expect(screen.getByText("Excluded: Too senior, On-site")).toBeInTheDocument();
    expect(screen.getByRole("combobox")).toHaveValue("EG");
  });

  it("names an unspecified country and omits optional evidence lines", () => {
    const sparse = {
      ...evidence,
      content_changed: false,
      remote_eligibility: null,
      geographic_eligibility: {
        state: "UNKNOWN",
        country: null,
        reason: "Not stated.",
        excerpt: null,
      },
    } as unknown as ListingEvidence;
    mount({
      jobId: "j1",
      evidence: sparse,
      review: { ...review, excluded_reasons: [] },
    });
    expect(screen.getByText(/Country not specified/)).toBeInTheDocument();
    expect(screen.queryByText(/Listing text changed/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Residence evidence/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Excluded:/)).not.toBeInTheDocument();
    expect(screen.getByRole("combobox")).toHaveValue("");
  });

  it("keeps a country outside the preset list selectable", () => {
    mount({
      jobId: "j1",
      evidence: {
        ...evidence,
        geographic_eligibility: { ...evidence.geographic_eligibility, country: "FR" },
      },
    });
    expect(screen.getByRole("option", { name: "FR" })).toBeInTheDocument();
    expect(screen.getByRole("combobox")).toHaveValue("FR");
  });

  it("refreshes with the chosen country and invalidates what depends on it", async () => {
    let sent: { eligibility_country?: string } | undefined;
    server.use(
      http.post("*/api/jobs/j1/refresh", async ({ request }) => {
        sent = (await request.json()) as typeof sent;
        return HttpResponse.json({
          job_id: "j1",
          status: "ok",
          listing_evidence: evidence,
        });
      }),
    );
    mount({ jobId: "j1" });
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox"), "DE");
    await user.click(screen.getByRole("button", { name: "Refresh listing evidence" }));
    expect(
      await screen.findByRole("button", { name: "Refresh listing evidence" }),
    ).toBeEnabled();
    expect(sent).toEqual({ eligibility_country: "DE" });
  });

  it("refreshes without a country when none is chosen", async () => {
    let sent: Record<string, unknown> | undefined;
    server.use(
      http.post("*/api/jobs/j1/refresh", async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          job_id: "j1",
          status: "ok",
          listing_evidence: evidence,
        });
      }),
    );
    mount({ jobId: "j1" });
    await userEvent.click(
      screen.getByRole("button", { name: "Refresh listing evidence" }),
    );
    await screen.findByRole("button", { name: "Refresh listing evidence" });
    expect(sent?.eligibility_country).toBeUndefined();
  });

  it("warns that saved evidence may be stale when the refresh fails", async () => {
    server.use(
      http.post("*/api/jobs/j1/refresh", () =>
        HttpResponse.json({ detail: "boom" }, { status: 502 }),
      ),
    );
    mount({ jobId: "j1", evidence });
    await userEvent.click(
      screen.getByRole("button", { name: "Refresh listing evidence" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Listing details could not be refreshed. Saved evidence may be out of date.",
    );
  });
});
