/**
 * The analytics page (plan 02 and plan 07).
 *
 * Two things on this page had no test behind them, and both were
 * invisible until the fixture existed. `GET /api/analytics/responses`
 * had no handler at all: in vitest the request was unhandled, the page
 * rendered `ErrorState` and nothing on it was reached, so a broken
 * rendering could not have failed a test. Now the handler answers a
 * literal fixture, and this file is what the chart, the weekly table
 * and the salary range table are exercised by.
 *
 * The salary assertions read the **rendered cell**, not the formatter:
 * a test that called `formatSalaryRange` directly would keep passing if
 * the wiring were lost.
 */

import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { RESPONSE_ANALYTICS } from "@/test/handlers";
import { renderAt, waitForRoute } from "@/test/render";

/** The "Range" cell of one currency row of the salary table. */
function salaryRangeCell(currency: string): HTMLElement {
  const header = screen.getByRole("rowheader", { name: currency });
  const row = header.closest("tr");
  if (!(row instanceof HTMLElement))
    throw new Error(`no ${currency} row in the salary table`);
  const [cell] = within(row).getAllByRole("cell");
  if (cell === undefined) throw new Error(`no range cell in the ${currency} row`);
  return cell;
}

/** The analytics page rendered with the shared fixture, settled. */
async function renderAnalytics() {
  renderAt("/analytics");
  await waitForRoute("Analytics");
}

describe("AnalyticsPage weekly chart", () => {
  it("renders the chart above the table it summarises", async () => {
    await renderAnalytics();

    const section = screen.getByRole("region", { name: "Weekly activity" });
    const chart = within(section).getByRole("img", {
      name: "Applications and rejections per week",
    });
    expect(chart).toBeInTheDocument();

    // Reading order is shape first, exact figures under it, and the
    // chart names its table so a screen reader is handed the figures
    // with the picture rather than a title and nothing else.
    const table = within(section).getByRole("table");
    expect(table).toHaveAttribute("id", "weekly-figures");
    expect(chart).toHaveAttribute("aria-describedby", "weekly-figures");
    expect(
      chart.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    // One bar per week per series, so a group exists for every entry.
    expect(section.querySelectorAll("rect")).toHaveLength(
      RESPONSE_ANALYTICS.timeline.length * 2,
    );
    // The table is still the accessible artifact and the source of the
    // exact figures, so the chart never replaced it.
    expect(
      within(table)
        .getAllByRole("rowheader")
        .map((node) => node.textContent),
    ).toEqual(RESPONSE_ANALYTICS.timeline.map((week) => week.week));
  });

  it("labels the axis with the short form of each week", async () => {
    await renderAnalytics();
    const chart = screen.getByRole("img", {
      name: "Applications and rejections per week",
    });
    for (const label of ["W36", "W37", "W38", "W39", "W40", "W41"]) {
      expect(within(chart).getByText(label)).toBeInTheDocument();
    }
  });

  it("keeps the weekly figures unchanged", async () => {
    await renderAnalytics();
    const section = screen.getByRole("region", { name: "Weekly activity" });
    const table = within(section).getByRole("table");
    const week = RESPONSE_ANALYTICS.timeline[RESPONSE_ANALYTICS.timeline.length - 1];
    if (week === undefined) throw new Error("the fixture timeline is empty");
    const row = within(table)
      .getAllByRole("row")
      .find((node) => node.textContent?.includes(week.week));
    if (row === undefined) throw new Error(`no row for ${week.week}`);
    // The final bucket holds one application and no rejections, so its
    // rejection rate is a real 0% rather than an unmeasurable null.
    // Read cell by cell: `textContent` of the whole row would be
    // satisfied by the week's own label, which pins nothing.
    expect(
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent),
    ).toEqual([String(week.applications), String(week.rejections), "0%"]);
  });
});

describe("AnalyticsPage salary ranges", () => {
  it("renders a range that disclosed both bounds", async () => {
    await renderAnalytics();
    expect(salaryRangeCell("USD")).toHaveTextContent("90000 - 120000");
  });

  it("renders a floor-only range as the floor it disclosed", async () => {
    await renderAnalytics();
    expect(salaryRangeCell("EGP")).toHaveTextContent("From 180000");
  });

  it("renders a ceiling-only range as the ceiling it disclosed", async () => {
    await renderAnalytics();
    expect(salaryRangeCell("EUR")).toHaveTextContent("Up to 85000");
  });

  it("renders a range that disclosed neither bound as not stated", async () => {
    server.use(
      http.get("/api/analytics/responses", () =>
        HttpResponse.json({
          ...RESPONSE_ANALYTICS,
          average_salary: {
            by_currency: [
              {
                currency: "GBP",
                postings: 2,
                average_min_annual: null,
                average_max_annual: null,
              },
            ],
            sample_size: 2,
          },
        }),
      ),
    );
    await renderAnalytics();
    expect(salaryRangeCell("GBP")).toHaveTextContent("Not stated");
  });

  it('still shows the "no salary data" branch when nothing was normalized', async () => {
    server.use(
      http.get("/api/analytics/responses", () =>
        HttpResponse.json({
          ...RESPONSE_ANALYTICS,
          average_salary: { by_currency: [], sample_size: 0 },
        }),
      ),
    );
    await renderAnalytics();
    expect(
      screen.getByText("No normalized salary data is available yet."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("rowheader", { name: "USD" })).toBeNull();
  });
});
