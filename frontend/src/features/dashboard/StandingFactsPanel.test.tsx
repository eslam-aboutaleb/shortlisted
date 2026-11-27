import { describe, expect, it } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";

import { server } from "@/test/server";
import { renderAt, waitForRoute } from "@/test/render";

import { dashboardHandlers, dashboardSummary } from "./msw";
import type { StandingFact } from "@/lib/api";

const fact = (over: Partial<StandingFact>): StandingFact => ({
  key: "gender",
  fact_id: null,
  label: "Gender",
  value: "",
  source: "",
  ...over,
});

describe("StandingFactsPanel", () => {
  it("shows CV-read and user-stated values and leaves the rest empty", async () => {
    server.use(
      http.get("/api/standing-facts", () =>
        HttpResponse.json({
          slots: [
            fact({
              key: "location",
              label: "Location / country of residence",
              value: "Cairo, Egypt",
              source: "cv",
            }),
            fact({
              key: "notice_period",
              label: "Notice period",
              value: "30 days",
              source: "user",
            }),
            fact({ key: "nationality", label: "Nationality / citizenship" }),
          ],
          other: [
            fact({
              key: "x1",
              label: "High school mathematics grade",
              value: "A",
              source: "user",
            }),
          ],
        }),
      ),
    );
    server.use(...dashboardHandlers({ summary: dashboardSummary() }));
    renderAt("/");
    await waitForRoute("Dashboard");
    expect(await screen.findByText("Cairo, Egypt")).toBeTruthy();
    expect(screen.getAllByText("from CV").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("30 days")).toBeTruthy();
    expect(screen.getByText("High school mathematics grade")).toBeTruthy();
    expect(screen.getAllByText("Not set. The assistant will ask once.").length).toBe(1);
  });

  it("saves an edit through the same store", async () => {
    let saved: unknown = null;
    server.use(
      http.get("/api/standing-facts", () =>
        HttpResponse.json({
          slots: [
            fact({
              key: "notice_period",
              label: "Notice period",
              value: "30 days",
              source: "user",
            }),
          ],
          other: [],
        }),
      ),
      http.put("/api/standing-facts/notice_period", async ({ request }) => {
        saved = await request.json();
        return HttpResponse.json(
          fact({ key: "notice_period", value: "Immediate", source: "user" }),
        );
      }),
    );
    server.use(...dashboardHandlers({ summary: dashboardSummary() }));
    renderAt("/");
    await waitForRoute("Dashboard");
    await userEvent.click(
      await screen.findByRole("button", { name: "Edit Notice period" }),
    );
    const input = screen.getByLabelText("Notice period value");
    await userEvent.clear(input);
    await userEvent.type(input, "Immediate");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved).toEqual({ value: "Immediate" }));
  });
});
