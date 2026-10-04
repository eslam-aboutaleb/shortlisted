/**
 * Input contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Input } from "./input";

describe("Input", () => {
  it("renders", () => {
    render(<Input aria-label="Email" />);
    expect(
      screen.getByLabelText("Email"),
    ).toBeInTheDocument();
  });

  it("accepts typing", async () => {
    const onChange = vi.fn();
    render(<Input aria-label="Email" onChange={onChange} />);
    await userEvent.type(
      screen.getByLabelText("Email"),
      "a@b.c",
    );
    expect(onChange).toHaveBeenCalled();
  });

  it("is keyboard-focusable, with no ring of its own", () => {
    render(<Input aria-label="Email" />);
    const input = screen.getByLabelText("Email");
    input.focus();
    expect(document.activeElement).toBe(input);
    expect(renderedClassViolations(input.className)).toEqual(
      [],
    );
  });

  it("is disabled and does not accept input", async () => {
    const onChange = vi.fn();
    render(
      <Input aria-label="Email" disabled onChange={onChange} />,
    );
    const input = screen.getByLabelText("Email");
    expect(input).toBeDisabled();
    await userEvent.type(input, "x");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("renders only token classes, including a caller override", () => {
    render(
      <Input aria-label="Email" className="bg-canvas" />,
    );
    const input = screen.getByLabelText("Email");
    expect(input.className).toContain("bg-canvas");
    expect(renderedClassViolations(input.className)).toEqual(
      [],
    );
  });

  it("forwards the ref", () => {
    const ref = vi.fn();
    render(<Input aria-label="Email" ref={ref} />);
    expect(ref).toHaveBeenCalledOnce();
  });
});
