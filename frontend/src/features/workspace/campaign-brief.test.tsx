import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CampaignBrief } from "./CampaignBrief";
import type { CampaignBriefData } from "./types";

const mockBrief: CampaignBriefData = {
  roles: ["Senior Frontend Engineer"],
  seniority_levels: ["SENIOR"],
  locations: ["Remote", "London"],
  remote_scope: "global",
  local_salary: {
    amount: 100000,
    currency: "EUR",
    period: "YEARLY",
    type: "gross",
  },
  intl_salary: {
    amount: 130000,
    currency: "USD",
    period: "YEARLY",
    type: "gross",
  },
  hard_salary_floor: {
    amount: 85000,
    currency: "EUR",
    period: "YEARLY",
  },
  excluded_companies: ["SpamCorp"],
  selected_cv_id: "cv-1",
  selected_cv_label: "My_Frontend_CV.pdf",
  mode: "BATCH_CONFIRMED",
  daily_budget: 10,
  weekly_budget: 40,
  authorization_scope: "Scoped applications",
};

describe("CampaignBrief", () => {
  it("renders header summary and expands details", async () => {
    const user = userEvent.setup();
    render(<CampaignBrief brief={mockBrief} onSaveBrief={vi.fn()} />);

    expect(screen.getByText("Active Campaign Brief")).toBeInTheDocument();
    expect(screen.getByText("BATCH_CONFIRMED")).toBeInTheDocument();

    const expandButton = screen.getByLabelText(/expand campaign brief/i);
    await user.click(expandButton);

    expect(screen.getByText("Target Seniority")).toBeInTheDocument();
    expect(screen.getByText(/100,000/)).toBeInTheDocument();
    expect(screen.getByText(/130,000/)).toBeInTheDocument();
    expect(screen.getByText(/SpamCorp/)).toBeInTheDocument();
  });

  it("enters edit mode, allows adding exclusions, and computes diff on save", async () => {
    const user = userEvent.setup();
    const handleSave = vi.fn();
    const handleExclusionAdded = vi.fn();

    render(
      <CampaignBrief
        brief={mockBrief}
        onSaveBrief={handleSave}
        onExclusionAdded={handleExclusionAdded}
      />,
    );

    const editBtn = screen.getByRole("button", { name: /edit brief/i });
    await user.click(editBtn);

    const exclusionInput = screen.getByPlaceholderText(/company name to exclude/i);
    await user.type(exclusionInput, "BadCompany");

    const excludeBtn = screen.getByRole("button", { name: "Exclude" });
    await user.click(excludeBtn);

    expect(handleExclusionAdded).toHaveBeenCalledWith("BadCompany");

    const saveBtn = screen.getByRole("button", { name: /save changes/i });
    await user.click(saveBtn);

    expect(handleSave).toHaveBeenCalled();
    const [savedData, diffs] = handleSave.mock.calls[0]!;
    expect(savedData.excluded_companies).toContain("BadCompany");
    expect(diffs.some((d: string) => d.includes("BadCompany"))).toBe(true);
  });
});
