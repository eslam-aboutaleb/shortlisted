import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ActivityGroup } from "./ActivityGroup";
import type { ActivityItem } from "./types";

const mockActivities: ActivityItem[] = [
  {
    id: "act-1",
    correlation_id: "corr-1",
    job_id: "job-1",
    job_title: "Senior Engineer",
    company: "Google",
    milestone: "confirmed",
    status: "succeeded",
    summary: "Submitted application to Google",
    timestamp: "10:00 AM",
    receipt: { application_id: "app-1" },
  },
  {
    id: "act-2",
    correlation_id: "corr-2",
    job_id: "job-2",
    job_title: "Staff Developer",
    company: "Meta",
    milestone: "filling",
    status: "running",
    summary: "Filling application form",
    timestamp: "10:05 AM",
  },
  {
    id: "act-3",
    correlation_id: "corr-3",
    job_id: "job-3",
    job_title: "Lead Architect",
    company: "Apple",
    milestone: "waiting_for_input",
    status: "blocked",
    summary: "Blocked on MFA verification",
    timestamp: "10:10 AM",
  },
  {
    id: "act-4",
    correlation_id: "corr-4",
    job_id: "job-4",
    job_title: "Cloud Specialist",
    company: "Amazon",
    milestone: "preparing",
    status: "failed",
    summary: "Upload failed",
    timestamp: "10:15 AM",
    error: "ATS endpoint 503",
  },
];

describe("ActivityGroup", () => {
  it("renders authoritative counts without fake progress bars", () => {
    render(<ActivityGroup items={mockActivities} />);

    expect(screen.getByText("Run Activity")).toBeInTheDocument();
    expect(screen.getByText(/1 Confirmed/)).toBeInTheDocument();
    expect(screen.getByText(/1 In Progress/)).toBeInTheDocument();
    expect(screen.getByText(/1 Waiting Input/)).toBeInTheDocument();
    expect(screen.getByText(/1 Blocked\/Failed/)).toBeInTheDocument();
  });

  it("handles collapsing, expanding and item actions", async () => {
    const user = userEvent.setup();
    const handleOpenJob = vi.fn();
    const handleOpenApp = vi.fn();
    const handleRetry = vi.fn();
    const handleSkip = vi.fn();

    render(
      <ActivityGroup
        items={mockActivities}
        onOpenJob={handleOpenJob}
        onOpenApplication={handleOpenApp}
        onRetryItem={handleRetry}
        onSkipItem={handleSkip}
      />,
    );

    expect(screen.getByText(/Senior Engineer @ Google/)).toBeInTheDocument();

    const jobBtn = screen.getAllByRole("button", { name: /job/i })[0];
    await user.click(jobBtn!);
    expect(handleOpenJob).toHaveBeenCalledWith("job-1");

    const reviewBtn = screen.getByRole("button", { name: /review/i });
    await user.click(reviewBtn);
    expect(handleOpenApp).toHaveBeenCalledWith("app-1");

    const retryBtn = screen.getByRole("button", { name: /retry/i });
    await user.click(retryBtn);
    expect(handleRetry).toHaveBeenCalledWith("act-4");

    const skipBtn = screen.getAllByRole("button", { name: /skip/i })[0];
    await user.click(skipBtn!);
    expect(handleSkip).toHaveBeenCalledWith("act-3");

    // Test collapse
    const collapseBtn = screen.getByRole("button", { name: /collapse/i });
    await user.click(collapseBtn);
    expect(screen.queryByText(/Senior Engineer @ Google/)).not.toBeInTheDocument();
  });
});
