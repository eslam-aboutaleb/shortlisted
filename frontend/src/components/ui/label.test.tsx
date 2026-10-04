/**
 * Label contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Input } from "./input";
import { Label } from "./label";

describe("Label", () => {
  it("renders its text", () => {
    render(<Label>Email</Label>);
    expect(
      screen.getByText("Email"),
    ).toBeInTheDocument();
  });

  it("associates with its control", () => {
    render(
      <>
        <Label htmlFor="email">Email</Label>
        <Input id="email" />
      </>,
    );
    expect(
      screen.getByLabelText("Email"),
    ).toBeInTheDocument();
  });

  it("is keyboard-focusable through its control", () => {
    render(
      <>
        <Label htmlFor="email">Email</Label>
        <Input id="email" />
      </>,
    );
    const input = screen.getByLabelText("Email");
    input.focus();
    expect(document.activeElement).toBe(input);
  });

  it("renders only token classes", () => {
    render(<Label>Email</Label>);
    expect(
      renderedClassViolations(
        screen.getByText("Email").className,
      ),
    ).toEqual([]);
  });

  it("forwards the ref", () => {
    const ref = vi.fn();
    render(<Label ref={ref}>Email</Label>);
    expect(ref).toHaveBeenCalledOnce();
  });
});
