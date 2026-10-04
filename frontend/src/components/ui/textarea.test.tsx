/**
 * Textarea contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Textarea } from "./textarea";

describe("Textarea", () => {
  it("renders", () => {
    render(<Textarea aria-label="Notes" />);
    expect(
      screen.getByLabelText("Notes"),
    ).toBeInTheDocument();
  });

  it("accepts typing", async () => {
    const onChange = vi.fn();
    render(
      <Textarea aria-label="Notes" onChange={onChange} />,
    );
    await userEvent.type(
      screen.getByLabelText("Notes"),
      "hello",
    );
    expect(onChange).toHaveBeenCalled();
  });

  it("is keyboard-focusable, with no ring of its own", () => {
    render(<Textarea aria-label="Notes" />);
    const textarea = screen.getByLabelText("Notes");
    textarea.focus();
    expect(document.activeElement).toBe(textarea);
    expect(
      renderedClassViolations(textarea.className),
    ).toEqual([]);
  });

  it("is disabled and does not accept input", async () => {
    const onChange = vi.fn();
    render(
      <Textarea
        aria-label="Notes"
        disabled
        onChange={onChange}
      />,
    );
    const textarea = screen.getByLabelText("Notes");
    expect(textarea).toBeDisabled();
    await userEvent.type(textarea, "x");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("renders only token classes, including a caller override", () => {
    render(
      <Textarea aria-label="Notes" className="bg-canvas" />,
    );
    const textarea = screen.getByLabelText("Notes");
    expect(textarea.className).toContain("bg-canvas");
    expect(
      renderedClassViolations(textarea.className),
    ).toEqual([]);
  });

  it("forwards the ref", () => {
    const ref = vi.fn();
    render(<Textarea aria-label="Notes" ref={ref} />);
    expect(ref).toHaveBeenCalledOnce();
  });
});
