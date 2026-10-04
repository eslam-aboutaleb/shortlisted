/**
 * Switch contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Switch } from "./switch";

describe("Switch", () => {
  it("renders as an off switch", () => {
    render(<Switch aria-label="Notifications" />);
    const toggle = screen.getByRole("switch");
    expect(toggle).toBeInTheDocument();
    expect(toggle).not.toBeChecked();
  });

  it("toggles when clicked", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Switch
        aria-label="Notifications"
        onCheckedChange={onCheckedChange}
      />,
    );
    const toggle = screen.getByRole("switch");
    await userEvent.click(toggle);
    expect(toggle).toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(true);
    await userEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(false);
  });

  it("toggles with the Space key", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Switch
        aria-label="Notifications"
        onCheckedChange={onCheckedChange}
      />,
    );
    const toggle = screen.getByRole("switch");
    toggle.focus();
    await userEvent.keyboard(" ");
    expect(toggle).toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(true);
  });

  it("renders a controlled checked state", () => {
    render(<Switch aria-label="Notifications" checked />);
    expect(screen.getByRole("switch")).toBeChecked();
  });

  it("is disabled", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Switch
        aria-label="Notifications"
        disabled
        onCheckedChange={onCheckedChange}
      />,
    );
    const toggle = screen.getByRole("switch");
    expect(toggle).toBeDisabled();
    await userEvent.click(toggle);
    expect(onCheckedChange).not.toHaveBeenCalled();
  });

  it("receives focus, with no ring of its own", () => {
    render(<Switch aria-label="Notifications" />);
    const toggle = screen.getByRole("switch");
    toggle.focus();
    expect(document.activeElement).toBe(toggle);
    expect(renderedClassViolations(toggle.className)).toEqual(
      [],
    );
  });

  it("renders only token classes", () => {
    render(<Switch aria-label="Notifications" />);
    expect(
      renderedClassViolations(
        screen.getByRole("switch").className,
      ),
    ).toEqual([]);
  });
});
