/**
 * Skeleton contract (plan F1, Task 3).
 *
 * A skeleton is a placeholder surface: it must
 * be a token surface, and its pulse animation
 * is removed by the global
 * `prefers-reduced-motion` rule.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Skeleton } from "./skeleton";

describe("Skeleton", () => {
  it("renders", () => {
    render(<Skeleton data-testid="skel" />);
    expect(
      screen.getByTestId("skel"),
    ).toBeInTheDocument();
  });

  it("pulses, so the placeholder reads as transient", () => {
    render(<Skeleton data-testid="skel" />);
    expect(
      screen.getByTestId("skel").className,
    ).toContain("animate-pulse");
  });

  it("renders only token classes", () => {
    render(<Skeleton data-testid="skel" />);
    expect(
      renderedClassViolations(
        screen.getByTestId("skel").className,
      ),
    ).toEqual([]);
  });

  it("lets a caller size it with token classes", () => {
    render(
      <Skeleton data-testid="skel" className="h-4 w-32" />,
    );
    const skeleton = screen.getByTestId("skel");
    expect(skeleton.className).toContain("h-4");
    expect(skeleton.className).toContain("w-32");
    expect(
      renderedClassViolations(skeleton.className),
    ).toEqual([]);
  });
});
