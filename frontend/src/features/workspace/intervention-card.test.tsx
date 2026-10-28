import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { InterventionCard } from "./InterventionCard";
import type { InterventionData } from "./types";

const mockMissingAnswer: InterventionData = {
  id: "int-1",
  job_id: "job-1",
  job_title: "Fullstack Engineer",
  company: "Stripe",
  application_id: "app-1",
  kind: "missing_answer",
  question_text: "Years of experience with React?",
  description: "Form requires personal years of experience statement.",
  options: ["3-5 years", "5-8 years", "8+ years"],
  resolved: false,
};

const mockCaptcha: InterventionData = {
  id: "int-2",
  job_id: "job-2",
  job_title: "Backend Engineer",
  company: "Cloudflare",
  application_id: "app-2",
  kind: "captcha_mfa_login",
  description: "Turnstile challenge presented before form submission.",
  resolved: false,
};

describe("InterventionCard", () => {
  it("renders missing answer options, allows selecting, and submitting with bank checkbox", async () => {
    const user = userEvent.setup();
    const handleResolve = vi.fn().mockResolvedValue(undefined);

    render(
      <InterventionCard
        intervention={mockMissingAnswer}
        onResolveAnswer={handleResolve}
      />,
    );

    expect(screen.getByText(/Fullstack Engineer @ Stripe/)).toBeInTheDocument();
    expect(screen.getByText("Years of experience with React?")).toBeInTheDocument();

    const optionBtn = screen.getByRole("button", { name: "5-8 years" });
    await user.click(optionBtn);

    const submitBtn = screen.getByRole("button", { name: /continue application/i });
    await user.click(submitBtn);

    expect(handleResolve).toHaveBeenCalledWith("int-1", "5-8 years", true);
  });

  it("renders browser takeover button on desktop and mobile notice on mobile", async () => {
    const user = userEvent.setup();
    const handleTakeover = vi.fn();

    const { rerender } = render(
      <InterventionCard
        intervention={mockCaptcha}
        onTriggerTakeover={handleTakeover}
        isMobile={false}
      />,
    );

    const takeoverBtn = screen.getByRole("button", { name: /open browser takeover/i });
    await user.click(takeoverBtn);
    expect(handleTakeover).toHaveBeenCalledWith("app-2");

    rerender(
      <InterventionCard
        intervention={mockCaptcha}
        onTriggerTakeover={handleTakeover}
        isMobile={true}
      />,
    );

    expect(
      screen.getByText(/remote browser takeover is not supported on mobile/i),
    ).toBeInTheDocument();
  });
});
