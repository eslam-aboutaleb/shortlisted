/**
 * Badge contract (plan F1, Task 3).
 *
 * A badge's variant is a colour, so every
 * variant is checked against the token guard.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Badge } from "./badge";

describe("Badge", () => {
  it("renders its text", () => {
    render(<Badge>New</Badge>);
    expect(
      screen.getByText("New"),
    ).toBeInTheDocument();
  });

  it("renders every variant as token classes", () => {
    for (const variant of [
      "default",
      "secondary",
      "destructive",
      "outline",
    ] as const) {
      const { unmount } = render(
        <Badge variant={variant}>New</Badge>,
      );
      const badge = screen.getByText("New");
      expect(
        renderedClassViolations(badge.className),
        `${variant}: ${badge.className}`,
      ).toEqual([]);
      unmount();
    }
  });

  it("lets a caller override the variant classes", () => {
    render(<Badge className="bg-canvas">New</Badge>);
    const badge = screen.getByText("New");
    const classes = badge.className.split(/\s+/);
    expect(classes).toContain("bg-canvas");
    expect(classes).not.toContain("bg-accent");
    expect(renderedClassViolations(badge.className)).toEqual(
      [],
    );
  });
});
