import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SearchResults } from "./SearchResults";

describe("evidence-backed search results", () => {
  it("keeps geographic evidence separate from personal fit and offers inspection for excluded jobs", async () => {
    const inspect = vi.fn();
    const prepare = vi.fn();
    render(
      <SearchResults
        onInspect={inspect}
        onPrepare={prepare}
        receipt={{
          call_id: "actual-call",
          tool_name: "search_jobs",
          input_args: {},
          output_result: {
            status: "partial",
            jobs: [
              {
                id: "owned-good",
                title: "Python Engineer",
                verification: { geographic_hiring: "confirmed" },
                ranking: {
                  reasons: ["Query terms: python", "Personal fit has not been scored"],
                },
              },
            ],
            excluded_jobs: [
              {
                id: "owned-excluded",
                title: "Excluded Role",
                excluded_reasons: ["geographic_hiring_excluded"],
              },
            ],
          },
        }}
      />,
    );
    expect(screen.getByText(/Geographic hiring: confirmed/)).toHaveTextContent(
      "Personal work authorization: unknown",
    );
    expect(screen.getByText("Personal fit has not been scored")).toBeVisible();
    await userEvent.click(screen.getByText("Excluded listings (1)"));
    const excluded = screen.getByText("Excluded Role").closest("li")!;
    expect(
      within(excluded).queryByRole("button", { name: "Prepare for review" }),
    ).toBeNull();
    await userEvent.click(
      within(excluded).getByRole("button", { name: "Inspect excluded role" }),
    );
    expect(inspect).toHaveBeenCalledWith("owned-excluded");
    expect(prepare).not.toHaveBeenCalled();
  });
});
