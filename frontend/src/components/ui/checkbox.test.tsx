/**
 * Checkbox contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Checkbox } from "./checkbox";

describe("Checkbox", () => {
  it("renders as an unchecked checkbox", () => {
    render(<Checkbox aria-label="Accept terms" />);
    const checkbox = screen.getByRole("checkbox");
    expect(checkbox).toBeInTheDocument();
    expect(checkbox).not.toBeChecked();
  });

  it("toggles when clicked", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Checkbox
        aria-label="Accept terms"
        onCheckedChange={onCheckedChange}
      />,
    );
    const checkbox = screen.getByRole("checkbox");
    await userEvent.click(checkbox);
    expect(checkbox).toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(true);
    await userEvent.click(checkbox);
    expect(checkbox).not.toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(false);
  });

  it("toggles with the Space key", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Checkbox
        aria-label="Accept terms"
        onCheckedChange={onCheckedChange}
      />,
    );
    const checkbox = screen.getByRole("checkbox");
    checkbox.focus();
    await userEvent.keyboard(" ");
    expect(checkbox).toBeChecked();
    expect(onCheckedChange).toHaveBeenCalledWith(true);
  });

  it("renders a controlled checked state", () => {
    render(<Checkbox aria-label="Accept terms" checked />);
    expect(screen.getByRole("checkbox")).toBeChecked();
  });

  it("is disabled", async () => {
    const onCheckedChange = vi.fn();
    render(
      <Checkbox
        aria-label="Accept terms"
        disabled
        onCheckedChange={onCheckedChange}
      />,
    );
    const checkbox = screen.getByRole("checkbox");
    expect(checkbox).toBeDisabled();
    await userEvent.click(checkbox);
    expect(onCheckedChange).not.toHaveBeenCalled();
  });

  it("receives focus, with no ring of its own", () => {
    render(<Checkbox aria-label="Accept terms" />);
    const checkbox = screen.getByRole("checkbox");
    checkbox.focus();
    expect(document.activeElement).toBe(checkbox);
    expect(renderedClassViolations(checkbox.className)).toEqual(
      [],
    );
  });

  it("renders only token classes", () => {
    render(<Checkbox aria-label="Accept terms" />);
    expect(
      renderedClassViolations(
        screen.getByRole("checkbox").className,
      ),
    ).toEqual([]);
  });
});
