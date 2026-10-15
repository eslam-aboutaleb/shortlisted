/**
 * Sticky action bar tests (plan 00).
 *
 * The bar is a positioning primitive with no
 * behaviour, so there is little to assert: it renders
 * its children, it pins itself, and a caller's
 * `className` wins over the default chrome.
 *
 * What these tests deliberately do not assert:
 * stickiness itself. jsdom has no layout engine, so
 * "stays visible while the content scrolls under it"
 * is not unit-testable here - `sticky` in the class
 * string is only a claim about CSS, not about pixels.
 * That claim is carried by the consumers' e2e visual
 * baselines (plan 01, plan 05), which do have a real
 * viewport to scroll.
 *
 * The token-class guard is not re-asserted here: the
 * source scan in `src/styles/component-tokens.test.ts`
 * already covers every `.tsx` under this directory,
 * including this component.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StickyActionBar } from "./sticky-action-bar";

describe("StickyActionBar", () => {
  it("renders its children", () => {
    render(<StickyActionBar>Save</StickyActionBar>);
    expect(screen.getByText("Save")).toBeInTheDocument();
  });

  it("pins itself to the bottom of the scrolling container", () => {
    // The contract both consumers depend on: whatever
    // action they put inside stays reachable.
    const { container } = render(<StickyActionBar>Save</StickyActionBar>);
    expect(container.firstElementChild?.className).toContain("sticky");
    expect(container.firstElementChild?.className).toContain("bottom-0");
  });

  it("lets a caller override the default padding", () => {
    // tailwind-merge dedupes conflicting utilities, so
    // the default padding must not survive a caller's.
    const { container } = render(
      <StickyActionBar className="px-8">Save</StickyActionBar>,
    );
    expect(container.firstElementChild?.className).not.toContain("px-4");
    expect(container.firstElementChild?.className).toContain("px-8");
  });
});
