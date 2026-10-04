/**
 * Progress contract (plan F1, Task 3).
 *
 * A progress bar exposes its value to
 * assistive technology through the
 * `progressbar` role and the
 * `aria-valuenow` / `aria-valuemin` /
 * `aria-valuemax` attributes, and is
 * indeterminate when it has no value.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Progress } from "./progress";

describe("Progress", () => {
  it("renders with its value exposed", () => {
    render(
      <Progress aria-label="Uploading" value={50} />,
    );
    const bar = screen.getByRole("progressbar");
    expect(bar).toBeInTheDocument();
    expect(bar).toHaveAttribute(
      "aria-valuenow",
      "50",
    );
    expect(bar).toHaveAttribute(
      "aria-valuemin",
      "0",
    );
    expect(bar).toHaveAttribute(
      "aria-valuemax",
      "100",
    );
    expect(bar).toHaveAttribute(
      "aria-label",
      "Uploading",
    );
  });

  it("clamps the value to the range", () => {
    render(
      <Progress aria-label="Uploading" value={150} />,
    );
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute(
      "aria-valuenow",
      "100",
    );
  });

  it("is indeterminate without a value", () => {
    render(<Progress />);
    const bar = screen.getByRole("progressbar");
    expect(bar).not.toHaveAttribute(
      "aria-valuenow",
    );
    expect(bar).toHaveAttribute(
      "data-state",
      "indeterminate",
    );
  });

  it("renders only token classes", () => {
    render(
      <Progress aria-label="Uploading" value={50} />,
    );
    const bar = screen.getByRole("progressbar");
    expect(
      renderedClassViolations(bar.className),
    ).toEqual([]);
    const indicator = bar.firstElementChild;
    expect(indicator).toBeTruthy();
    expect(
      renderedClassViolations(
        indicator!.className,
      ),
    ).toEqual([]);
  });
});
