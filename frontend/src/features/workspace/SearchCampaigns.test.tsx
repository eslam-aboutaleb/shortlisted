import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { SETTINGS } from "@/test/handlers";
import "@/test/render";
import type { SearchCampaign } from "@/lib/api";

import { SearchCampaigns } from "./SearchCampaigns";

const WAIT = { timeout: 8_000 };

function campaign(over: Record<string, unknown> = {}): SearchCampaign {
  return {
    id: "camp-1",
    name: "Python engineer",
    query: "python engineer",
    status: "ACTIVE",
    revision: 3,
    source_names: ["greenhouse", "lever"],
    eligibility_country: "EG",
    last_run_key: "run-1",
    preferences: {
      ...SETTINGS,
      workplace_types: ["REMOTE"],
      excluded_companies: { names: ["Acme"], mode: "exact" },
    },
    ...over,
  } as unknown as SearchCampaign;
}

function mount(onSearch = vi.fn(), busy = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <SearchCampaigns onSearch={onSearch} busy={busy} />
    </QueryClientProvider>,
  );
  return { onSearch, user: userEvent.setup() };
}

async function opened(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByText("Saved search campaigns", { selector: "summary" }));
}

describe("SearchCampaigns", () => {
  it("lists a campaign with its sources, eligibility, arrangement and exclusions", async () => {
    server.use(http.get("*/api/campaigns", () => HttpResponse.json([campaign()])));
    mount();
    expect(
      await screen.findByText("Python engineer · ACTIVE", {}, WAIT),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Sources: greenhouse, lever · Revision 3"),
    ).toBeInTheDocument();
    expect(screen.getByText("Eligibility country: EG")).toBeInTheDocument();
    expect(screen.getByText(/Work arrangement:/)).toHaveTextContent("REMOTE");
    expect(screen.getByText(/Excluded employers:/)).toHaveTextContent("Acme");
    expect(
      screen.getByText("A search result is saved for this campaign."),
    ).toBeInTheDocument();
  });

  it("says what is not specified or not saved", async () => {
    server.use(
      http.get("*/api/campaigns", () =>
        HttpResponse.json([
          campaign({
            eligibility_country: null,
            last_run_key: null,
            preferences: {
              ...SETTINGS,
              excluded_companies: { names: [], mode: "exact" },
            },
          }),
        ]),
      ),
    );
    mount();
    expect(
      await screen.findByText("Eligibility country: Not specified", {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByText(/Work arrangement:/)).toHaveTextContent("Not specified");
    expect(screen.getByText(/Excluded employers:/)).toHaveTextContent("None saved");
    expect(screen.queryByText(/search result is saved/)).not.toBeInTheDocument();
  });

  it("searches an active campaign", async () => {
    const c = campaign();
    server.use(http.get("*/api/campaigns", () => HttpResponse.json([c])));
    const { onSearch, user } = mount();
    await user.click(
      await screen.findByRole("button", { name: "Search Python engineer" }, WAIT),
    );
    expect(onSearch).toHaveBeenCalledWith(c);
  });

  it("disables searching while busy and for a paused campaign", async () => {
    server.use(
      http.get("*/api/campaigns", () =>
        HttpResponse.json([campaign({ status: "PAUSED" })]),
      ),
    );
    mount(vi.fn(), true);
    expect(
      await screen.findByRole("button", { name: "Search Python engineer" }, WAIT),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Resume Python engineer" })).toBeDisabled();
  });

  it("offers no actions on a cancelled campaign", async () => {
    server.use(
      http.get("*/api/campaigns", () =>
        HttpResponse.json([campaign({ status: "CANCELLED" })]),
      ),
    );
    mount();
    await screen.findByText("Python engineer · CANCELLED", {}, WAIT);
    expect(
      screen.queryByRole("button", { name: /Search Python engineer/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Cancel Python engineer/ }),
    ).not.toBeInTheDocument();
  });

  it("pauses with the revision it saw, and resumes a paused one", async () => {
    const sent: Array<{ status: string; expected_revision: number }> = [];
    let status = "ACTIVE";
    server.use(
      http.get("*/api/campaigns", () => HttpResponse.json([campaign({ status })])),
      http.patch("*/api/campaigns/camp-1", async ({ request }) => {
        const body = (await request.json()) as (typeof sent)[number];
        sent.push(body);
        status = body.status;
        return HttpResponse.json(campaign({ status }));
      }),
    );
    const { user } = mount();
    await user.click(
      await screen.findByRole("button", { name: "Pause Python engineer" }, WAIT),
    );
    expect(
      await screen.findByText("Python engineer · PAUSED", {}, WAIT),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Resume Python engineer" }));
    expect(
      await screen.findByText("Python engineer · ACTIVE", {}, WAIT),
    ).toBeInTheDocument();
    expect(sent).toEqual([
      { status: "PAUSED", expected_revision: 3 },
      { status: "ACTIVE", expected_revision: 3 },
    ]);
  });

  it("cancels a campaign", async () => {
    let sent = "";
    server.use(
      http.get("*/api/campaigns", () => HttpResponse.json([campaign()])),
      http.patch("*/api/campaigns/camp-1", async ({ request }) => {
        sent = ((await request.json()) as { status: string }).status;
        return HttpResponse.json(campaign({ status: "CANCELLED" }));
      }),
    );
    const { user } = mount();
    await user.click(
      await screen.findByRole("button", { name: "Cancel Python engineer" }, WAIT),
    );
    await vi.waitFor(() => expect(sent).toBe("CANCELLED"), WAIT);
  });

  it("tells the user to refresh when a change is refused, and re-reads the campaign", async () => {
    let reads = 0;
    server.use(
      http.get("*/api/campaigns", () => {
        reads += 1;
        return HttpResponse.json([campaign()]);
      }),
      http.patch("*/api/campaigns/camp-1", () =>
        HttpResponse.json({ detail: "Revision conflict" }, { status: 409 }),
      ),
    );
    const { user } = mount();
    await user.click(
      await screen.findByRole("button", { name: "Pause Python engineer" }, WAIT),
    );
    expect(await screen.findByText(/could not be changed/, {}, WAIT)).toBeInTheDocument();
    expect(reads).toBeGreaterThanOrEqual(2);
  });

  it("saves a campaign with the country and the remote-only choice, then clears the keywords", async () => {
    let sent: Record<string, unknown> = {};
    server.use(
      http.get("*/api/campaigns", () => HttpResponse.json([])),
      http.post("*/api/campaigns", async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(campaign());
      }),
    );
    const { user } = mount();
    await opened(user);
    const save = screen.getByRole("button", { name: "Save campaign" });
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText("Role keywords"), "  ML engineer ");
    await user.selectOptions(screen.getByLabelText("Eligibility country"), "EG");
    await user.click(screen.getByLabelText("Remote only"));
    await user.click(save);
    await vi.waitFor(
      () => expect(screen.getByLabelText("Role keywords")).toHaveValue(""),
      WAIT,
    );
    expect(sent).toEqual({
      query: "ML engineer",
      eligibility_country: "EG",
      workplace_types: ["REMOTE"],
    });
  });

  it("omits the country and workplace filter when neither is chosen", async () => {
    let sent: Record<string, unknown> = {};
    server.use(
      http.get("*/api/campaigns", () => HttpResponse.json([])),
      http.post("*/api/campaigns", async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(campaign());
      }),
    );
    const { user } = mount();
    await opened(user);
    await user.type(screen.getByLabelText("Role keywords"), "Data{Enter}");
    await vi.waitFor(() => expect(sent).toEqual({ query: "Data" }), WAIT);
  });

  it("keeps the typed keywords and explains when saving fails", async () => {
    server.use(
      http.get("*/api/campaigns", () => HttpResponse.json([])),
      http.post("*/api/campaigns", () =>
        HttpResponse.json({ detail: "no" }, { status: 500 }),
      ),
    );
    const { user } = mount();
    await opened(user);
    await user.type(screen.getByLabelText("Role keywords"), "Data");
    await user.click(screen.getByRole("button", { name: "Save campaign" }));
    expect(
      await screen.findByText(/campaign could not be saved/, {}, WAIT),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Role keywords")).toHaveValue("Data");
  });

  it("offers a retry when campaigns cannot be loaded", async () => {
    let fail = true;
    server.use(
      http.get("*/api/campaigns", () =>
        fail
          ? HttpResponse.json({ detail: "down" }, { status: 500 })
          : HttpResponse.json([campaign()]),
      ),
    );
    const { user } = mount();
    expect(
      await screen.findByText(/Campaigns unavailable/, {}, WAIT),
    ).toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByText("Python engineer · ACTIVE", {}, WAIT),
    ).toBeInTheDocument();
  });
});
