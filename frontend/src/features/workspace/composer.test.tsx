import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { WorkspaceComposer } from "./WorkspaceComposer";

describe("WorkspaceComposer", () => {
  it("renders input and handles Enter submit", async () => {
    const user = userEvent.setup();
    const handleSend = vi.fn().mockResolvedValue(true);

    render(<WorkspaceComposer onSendMessage={handleSend} />);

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

  it("shows no campaign or run controls", () => {
    render(<WorkspaceComposer onSendMessage={vi.fn().mockResolvedValue(true)} />);

    expect(screen.queryByText(/campaign/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /pause run/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /resume run/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /cancel run/i })).not.toBeInTheDocument();
  });
});
