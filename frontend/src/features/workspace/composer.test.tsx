import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { WorkspaceComposer } from "./WorkspaceComposer";

describe("WorkspaceComposer", () => {
  it("renders input, attached CV and handles Enter submit", async () => {
    const user = userEvent.setup();
    const handleSend = vi.fn().mockResolvedValue(true);

    render(
      <WorkspaceComposer
        onSendMessage={handleSend}
        activeResumeName="Senior_Lead_CV.pdf"
      />,
    );

    expect(screen.getByText("Senior_Lead_CV.pdf")).toBeInTheDocument();
    const textarea = screen.getByPlaceholderText(/message the assistant/i);

    await user.type(textarea, "Find remote staff roles");
    await user.keyboard("{Enter}");

    expect(handleSend).toHaveBeenCalledWith("Find remote staff roles");
  });

  it("handles Shift+Enter without sending message", async () => {
    const user = userEvent.setup();
    const handleSend = vi.fn().mockResolvedValue(true);

    render(<WorkspaceComposer onSendMessage={handleSend} />);
    const textarea = screen.getByPlaceholderText(/message the assistant/i);

    await user.type(textarea, "First line{Shift>}{Enter}{/Shift}Second line");
    expect(handleSend).not.toHaveBeenCalled();
  });

  it("renders run steering controls when campaign is running", async () => {
    const user = userEvent.setup();
    const handlePause = vi.fn();
    const handleResume = vi.fn();
    const handleCancel = vi.fn();
    const handleStopAudio = vi.fn();

    const { rerender } = render(
      <WorkspaceComposer
        onSendMessage={vi.fn().mockResolvedValue(true)}
        isRunning={true}
        isPaused={false}
        isPlayingAudio={true}
        onPauseCampaign={handlePause}
        onResumeCampaign={handleResume}
        onCancelCampaign={handleCancel}
        onStopAudio={handleStopAudio}
      />,
    );

    expect(screen.getByText("Campaign Running")).toBeInTheDocument();
    const stopAudioBtn = screen.getByRole("button", { name: /stop audio/i });
    await user.click(stopAudioBtn);
    expect(handleStopAudio).toHaveBeenCalled();

    const pauseBtn = screen.getByRole("button", { name: /pause run/i });
    await user.click(pauseBtn);
    expect(handlePause).toHaveBeenCalled();

    rerender(
      <WorkspaceComposer
        onSendMessage={vi.fn().mockResolvedValue(true)}
        isRunning={true}
        isPaused={true}
        isPlayingAudio={false}
        onPauseCampaign={handlePause}
        onResumeCampaign={handleResume}
        onCancelCampaign={handleCancel}
        onStopAudio={handleStopAudio}
      />,
    );

    expect(screen.getByText("Campaign Paused")).toBeInTheDocument();
    const resumeBtn = screen.getByRole("button", { name: /resume run/i });
    await user.click(resumeBtn);
    expect(handleResume).toHaveBeenCalled();

    const cancelBtn = screen.getByRole("button", { name: /cancel run/i });
    await user.click(cancelBtn);
    expect(handleCancel).toHaveBeenCalled();
  });
});
