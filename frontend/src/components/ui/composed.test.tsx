/**
 * Composed patterns (plan F1, Task 4).
 *
 * These are the combinations every page repeats: a
 * metric card, a status badge that never relies on
 * colour alone, and a confirmation dialog with
 * destructive and neutral actions. The page states
 * moved here from `components/layout/PageStates.tsx`;
 * their deep error contract stays pinned in
 * `layout/PageStates.test.tsx`, which now runs
 * through the compatibility re-export.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { useState } from "react";

import { renderedClassViolations } from "./token-classes";
import { ConfirmDialog } from "./confirm-dialog";
import type { ConfirmDialogProps } from "./confirm-dialog";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "./page-states";
import { StatCard } from "./stat-card";
import { StatusBadge } from "./status-badge";
import type { StatusBadgeStatus } from "./status-badge";

describe("StatCard", () => {
  it("renders the label, value and optional delta", () => {
    render(
      <StatCard
        label="Active applications"
        value="12"
        delta="+3 this week"
      />,
    );
    expect(
      screen.getByText("Active applications"),
    ).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(
      screen.getByText("+3 this week"),
    ).toBeInTheDocument();
  });

  it("renders without a delta", () => {
    render(<StatCard label="Views" value="48" />);
    expect(screen.getByText("Views")).toBeInTheDocument();
    expect(screen.getByText("48")).toBeInTheDocument();
  });

  it("carries no icon", () => {
    // A metric is a number, not a glyph: the card
    // is icon-free by design.
    const { container } = render(
      <StatCard label="Views" value="48" />,
    );
    expect(container.querySelector("svg")).toBeNull();
  });

  it("uses token classes only", () => {
    const { container } = render(
      <StatCard label="Views" value="48" delta="+1" />,
    );
    const card = container.firstElementChild;
    expect(card).not.toBeNull();
    expect(
      renderedClassViolations(
        (card as HTMLElement).className,
      ),
    ).toEqual([]);
  });
});

/** Every status and the text token that conveys it. */
const STATUS_TOKENS = {
  neutral: "text-secondary",
  info: "text-status-info",
  progress: "text-status-progress",
  ready: "text-status-ready",
  action: "text-status-action",
  success: "text-status-success",
  uncertain: "text-status-uncertain",
  danger: "text-status-danger",
} as const;

describe("StatusBadge", () => {
  it("renders the text label with the status token", () => {
    render(
      <StatusBadge status="success">Submitted</StatusBadge>,
    );
    const badge = screen.getByText("Submitted");
    expect(badge.className).toContain(
      "text-status-success",
    );
    expect(badge.className).toContain("border-border");
  });

  it("never conveys status by colour alone", () => {
    // The label is always rendered: a badge with no
    // text would be colour alone.
    const { container } = render(
      <StatusBadge status="danger">Rejected</StatusBadge>,
    );
    expect(container.textContent).toBe("Rejected");
  });

  it("maps every status to its token", () => {
    for (const [status, token] of Object.entries(
      STATUS_TOKENS,
    )) {
      const { unmount } = render(
        <StatusBadge status={status as StatusBadgeStatus}>
          {status}
        </StatusBadge>,
      );
      expect(
        screen.getByText(status).className,
      ).toContain(token);
      unmount();
    }
  });

  it("uses token classes only", () => {
    const { container } = render(
      <StatusBadge status="action">Interview</StatusBadge>,
    );
    expect(
      renderedClassViolations(
        (container.firstElementChild as HTMLElement)
          .className,
      ),
    ).toEqual([]);
  });
});

function ConfirmDialogFixture({
  description = "This cannot be undone.",
  variant = "neutral",
  onConfirm = vi.fn(),
}: {
  description?: string;
  variant?: ConfirmDialogProps["variant"];
  onConfirm?: () => void;
} = {}) {
  const [open, setOpen] = useState(true);
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={setOpen}
      title="Delete application?"
      description={description}
      confirmLabel="Delete"
      variant={variant}
      onConfirm={onConfirm}
    />
  );
}

describe("ConfirmDialog", () => {
  it("is labelled by its title and described", async () => {
    render(<ConfirmDialogFixture />);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-labelledby");
    expect(
      screen.getByText("Delete application?"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("This cannot be undone."),
    ).toBeInTheDocument();
  });

  it("closes on Escape", async () => {
    render(<ConfirmDialogFixture />);
    expect(
      await screen.findByRole("dialog"),
    ).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => {
      expect(
        screen.queryByRole("dialog"),
      ).not.toBeInTheDocument();
    });
  });

  it("traps focus inside, wrapping Tab", async () => {
    render(<ConfirmDialogFixture />);
    const dialog = await screen.findByRole("dialog");
    // Focus starts inside the dialog.
    expect(
      dialog.contains(document.activeElement),
    ).toBe(true);
    // The focusable elements, in DOM order, are
    // Cancel, Delete and the close control.
    screen
      .getByRole("button", { name: "Delete" })
      .focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Close" }),
    );
    // Tab from the last element wraps to the first.
    await userEvent.tab();
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Cancel" }),
    );
  });

  it("runs the action and closes", async () => {
    const onConfirm = vi.fn();
    render(<ConfirmDialogFixture onConfirm={onConfirm} />);
    await userEvent.click(
      screen.getByRole("button", { name: "Delete" }),
    );
    expect(onConfirm).toHaveBeenCalledOnce();
    await waitFor(() => {
      expect(
        screen.queryByRole("dialog"),
      ).not.toBeInTheDocument();
    });
  });

  it("styles the destructive variant as destructive", () => {
    render(<ConfirmDialogFixture variant="destructive" />);
    const confirm = screen.getByRole("button", {
      name: "Delete",
    });
    expect(confirm.className).toContain(
      "bg-status-danger-surface",
    );
    expect(confirm.className).toContain(
      "text-status-danger",
    );
  });

  it("styles the neutral variant as the default action", () => {
    render(<ConfirmDialogFixture variant="neutral" />);
    const confirm = screen.getByRole("button", {
      name: "Delete",
    });
    expect(confirm.className).toContain("bg-accent");
    expect(confirm.className).toContain(
      "text-accent-text",
    );
  });
});

describe("page states", () => {
  it("LoadingState announces itself as a status", () => {
    render(<LoadingState label="Loading jobs" />);
    expect(
      screen.getByRole("status"),
    ).toHaveTextContent("Loading jobs…");
  });

  it("EmptyState renders the title, description and action", () => {
    render(
      <EmptyState
        title="No jobs yet"
        description="Run a search to see matches."
        action={<button type="button">Search</button>}
      />,
    );
    expect(
      screen.getByText("No jobs yet"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Run a search to see matches."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Search" }),
    ).toBeInTheDocument();
  });

  it("ErrorState names the problem", () => {
    render(
      <ErrorState error={new Error("The API is unreachable.")} />,
    );
    expect(
      screen.getByRole("alert"),
    ).toHaveTextContent("Something went wrong");
    expect(
      screen.getByRole("alert"),
    ).toHaveTextContent("The API is unreachable.");
  });
});
