import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";

import * as icons from "./icons";

const ICONS = Object.entries(icons).filter(
  (
    entry,
  ): entry is [string, (props: React.SVGProps<SVGSVGElement>) => React.ReactElement] =>
    typeof entry[1] === "function",
);

/** The icons the UI primitives import by name: dropping one breaks a screen. */
const REQUIRED = [
  "Check",
  "X",
  "ChevronDown",
  "ChevronUp",
  "Search",
  "Sparkles",
  "Send",
  "Settings",
  "Briefcase",
  "FileText",
  "AlertTriangle",
  "RefreshCw",
] as const;

describe("icons", () => {
  it("exports every icon the primitives import", () => {
    for (const name of REQUIRED) {
      expect(icons).toHaveProperty(name);
    }
  });

  it("keeps a set wide enough for the screens", () => {
    // The set is trimmed to what the UI uses, so the count is a floor that
    // catches an accidental mass deletion rather than a fixed inventory.
    expect(ICONS.length).toBeGreaterThanOrEqual(24);
  });

  it.each(ICONS)("%s draws an svg with at least one shape", (_name, Icon) => {
    const { container } = render(<Icon />);
    const svg = container.querySelector("svg");
    expect(svg).not.toBeNull();
    expect(
      svg!.querySelector("path, circle, rect, line, polyline, polygon"),
    ).not.toBeNull();
  });

  it.each(ICONS)("%s is decorative unless the caller labels it", (_name, Icon) => {
    const { container } = render(<Icon />);
    expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it.each(ICONS)("%s passes size and class through to the svg", (_name, Icon) => {
    const { container } = render(<Icon className="size-7" data-testid="icon" />);
    const svg = container.querySelector("svg")!;
    expect(svg).toHaveClass("size-7");
    expect(svg).toHaveAttribute("data-testid", "icon");
  });
});
